(() => {
  'use strict';
  const base = '/pds-office-reports/payroll';
  const money = value => Number(value).toLocaleString('en-US', {style:'currency', currency:'USD'});
  const hours = value => Number(value || 0).toLocaleString('en-US', {maximumFractionDigits:2}) + ' h';
  const factors = {regular:1, ot:1.5, dt:2, pto:1, holiday:1};
  const labels = {sick_days:'Sick days',timecards:'Timecards', gross:'Est. gross pay', worked:'Hours worked', regular:'Regular', ot:'Overtime', dt:'Double time', holiday:'Holiday',
    pto:'Paid PTO', accrued:'PTO earned', used:'PTO used', balance:'Available PTO', rollup:'Roll Up', pending:'Awaiting approval', approved:'Approved cards', review:'Timecard hours to check', meal_review:'Meal reviews'};
  const isBank = key => ['balance','accrued','used'].includes(key);
  const format = (key,t) => key === 'timecards' ? String(t.reported_timecards ?? (Number(t.approved)+Number(t.pending))) : key === 'gross' ? (Number(t.unpriced) ? 'Wage needed' : money(t.gross)) :
    (['approved','pending','review','meal_review','sick_days'].includes(key) ? String(t[key]) : hours(t[key]));
  const shortDate = iso => new Date(iso + 'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'});
  const elem = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  function button(label, click, cls='btn') {
    const b = elem('button', label, cls); b.type='button'; b.onclick=click; return b;
  }
  function inputField(label, type, value) {
    const wrap = elem('label', label, 'pay-field'), input = elem('input', null, 'input');
    input.type=type; input.value=value; wrap.append(input);
    return {wrap, input};
  }
  function line(a, b) {
    const r=elem('div', null, 'pay-line');r.append(elem('span',a),elem('strong',b));return r;
  }
  const compactLabels = {gross:'Est. gross',ot:'OT',dt:'Double time',accrued:'PTO earned',balance:'Available PTO',
    approved:'Approved',pending:'Pending'};
  function tile(key,t,action,compact=false) {
    const b=button('',action,'pay-tile');
    b.dataset.metric=key;b.setAttribute('aria-haspopup','dialog');
    b.setAttribute('aria-label',labels[key]+' · '+format(key,t));b.title=labels[key];
    b.append(elem('span',compact?(compactLabels[key]||labels[key]):labels[key]),elem('strong',format(key,t)));
    if(key==='balance' && Number(t.pto_shortfall))b.append(elem('small',hours(t.pto_shortfall)+' over bank'));
    return b;
  }

  function wageHistory(profile={}, changes=[]) {
    const history=elem('details',null,'pay-wage-history');history.append(elem('summary','Wage history'));
    for(const change of [...changes].reverse()){
      const section=elem('section',null,'pay-day');
      section.append(line(change.effective_month,(change.previous_wage==null?'Unset':money(change.previous_wage))+' → '+money(change.wage)+'/h'),
        elem('span',change.reason),elem('small',[change.actor_name,new Date(change.changed_at).toLocaleString('en-US',
          {timeZone:'America/Los_Angeles',dateStyle:'medium',timeStyle:'short'})+' PT',change.source==='rollup'?'Roll Up':'Payroll'].join(' · ')));
      history.append(section);
    }
    for(const rate of profile.wage_history||[]){
      if(!changes.some(c=>c.effective_month===rate.effective_month))
        history.append(line(rate.effective_month,money(rate.wage)+'/h'));
    }
    if(Number(profile.wage)>0)history.append(line('Original rate',money(profile.wage)+'/h'));
    if(history.children.length===1)history.append(elem('p','No wage history.','hint'));
    return history;
  }
  function wageEditor({drawer,api,person,month,source,saved}) {
    drawer('Edit wage · '+person.name,(panel,overlay)=>{
      const form=elem('form',null,'pay-setting');
      const effective=inputField('Effective month','month',month), rate=inputField('Hourly wage','number',person.rate ?? '');
      const note=elem('label','Reason','pay-field'),reason=elem('input',null,'input');
      reason.required=rate.input.required=effective.input.required=true;reason.maxLength=300;
      rate.input.min='0';rate.input.step='.01';note.append(reason);
      const save=elem('button','Save wage','btn btn-orange'),error=elem('p','','pay-status');
      save.type='submit';error.setAttribute('role','status');form.append(effective.wrap,rate.wrap,note,save,error);
      panel.append(form,wageHistory(person.profile,person.settings.wage_changes));
      form.onsubmit=async event=>{
        event.preventDefault();save.disabled=true;
        try{
          await api(base+'/settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
            kind:'wage',employee:person.name,effective:effective.input.value+'-01',value:rate.input.value,
            reason:reason.value.trim(),source,revision:person.revision})});
          overlay.remove();await saved();
        }catch(err){error.textContent=err.message;save.disabled=false;}
      };
    });
  }
  function mount(host, {api, drawer, editCard, timeRange, saveCard, download, lock, initialMonth}) {
    const root=elem('section',null,'pay-report'),controls=elem('div',null,'pay-controls');
    const pacific=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
    const month=inputField('Month','month',initialMonth || pacific.slice(0,7)), start=inputField('From','date',''), end=inputField('Through','date','');
    const period=elem('select',null,'input'),periodLabel=elem('label','Period','pay-field');
    for(const label of ['Full month','1st–15th','16th–end','Custom dates'])period.add(new Option(label,label));
    period.setAttribute('aria-label','Period');periodLabel.append(period);controls.append(month.wrap,periodLabel,start.wrap,end.wrap);
    const top=elem('div',null,'pay-heading'),actions=elem('div',null,'pay-actions');
    const exportBtn=button('Export payroll CSV',()=>exportReport(),'btn btn-orange');
    actions.append(exportBtn,button('Lock report',async()=>{try{await lock();}catch(e){alert(e.message);}}));
    top.append(elem('h2','Payroll'),actions);
    const notice=elem('p',null,'pay-status');notice.setAttribute('role','status');
    const content=elem('div');root.append(top,controls,notice,content);host.replaceChildren(root);
    let data=null, serial=0;
    const params=()=>new URLSearchParams({start:start.input.value,end:end.input.value});
    async function exportReport(employee) {
      if(!data)return;
      const query=params(); if(employee)query.set('employee',employee);
      try{await download(base+'.csv?'+query,'PDS-payroll-'+(employee?employee+'-':'')+data.start+'-'+data.end+'.csv');}
      catch(e){alert(e.message);}
    }
    function dates() {
      const custom=period.value==='Custom dates';
      start.input.disabled=end.input.disabled=!custom;
      month.input.disabled=custom;
      if(!custom && month.input.value){
        const m=month.input.value, [y,n]=m.split('-').map(Number);
        start.input.value=m+(period.value==='16th–end'?'-16':'-01');
        end.input.value=m+'-'+(period.value==='1st–15th'?'15':new Date(y,n,0).getDate());
      }
      refresh();
    }
    async function refresh() {
      const rev=++serial;data=null;exportBtn.disabled=true;content.replaceChildren();
      if(!start.input.value || !end.input.value || start.input.value>end.input.value){notice.textContent='Choose a valid date range.';return;}
      notice.textContent='Loading payroll…';
      try {
        const result=await api(base+'?'+params());
        if(rev!==serial || !root.isConnected)return;
        data=result;exportBtn.disabled=false;notice.textContent='';draw();
      } catch(e){if(rev===serial){notice.replaceChildren(elem('span',e.message+' '),button('Retry',refresh));}}
    }
    function editSetting(person, kind, afterSave) {
      if(kind==='wage')return wageEditor({drawer,api,person,month:data.end.slice(0,7),source:'payroll',
        saved:async()=>{await refresh();if(data)afterSave();}});
      const config={salary:['Edit salary','Salary per half-month ($)',person.salary_rate],opening_balance:['Set opening balance','Balance at end of day (hours)',person.opening],accrual:['PTO accrual','Hours per credit',person.accrual],
        pto_adjustment:['PTO adjustment','Hours (+/−)',0],ot_adjustment:['OT adjustment','Hours (+/−)',0]}[kind];
      drawer(config[0]+' · '+person.name,(panel,overlay)=>{
        const form=elem('form',null,'pay-setting');
        const effective=inputField('Effective date','date',kind==='salary'?data.start.slice(0,7)+(Number(data.start.slice(-2))>=16?'-16':'-01'):pacific);
        const value=inputField(config[1],'number',config[2]);value.input.step='0.01';value.input.required=effective.input.required=true;
        if(['salary','accrual','opening_balance'].includes(kind))value.input.min='0';
        const save=elem('button','Save','btn btn-orange');save.type='submit';
        const warning=elem('p','','pay-status');warning.setAttribute('role','status');
        form.append(effective.wrap,value.wrap);
        const reason=inputField('Reason','text','');
        if(kind==='salary'){
          reason.input.required=true;form.append(reason.wrap,elem('small','Effective on the 1st or 16th.'));
        }
        if(kind==='opening_balance'){
          effective.input.max=pacific;reason.input.required=true;
          form.append(reason.wrap,elem('small','Credits and approved usage count from the following day.'));
        }
        if(kind==='accrual')form.append(elem('small','Credit dates · 1st and 15th'));
        if(kind.endsWith('adjustment'))form.append(elem('small','One adjustment per date. Saving replaces that date’s entry.'));
        form.append(save,warning);panel.append(form);
        form.onsubmit=async e=>{
          e.preventDefault();save.disabled=true;
          try {
            await api(kind==='opening_balance'?'/employees/payroll/opening-balance':base+'/settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
              employee:person.name,kind,effective:effective.input.value,value:value.input.value,reason:reason.input.value,revision:person.revision})});
            overlay.remove();await refresh();if(data)afterSave();
          } catch(err){warning.textContent=err.message;save.disabled=false;}
        };
      });
    }
    function personal(person,key,refreshCompany) {
      drawer(person.name+' · '+labels[key],(panel,overlay)=>{
        function render() {
          if(!data || !overlay.isConnected)return;
          person=data.people.find(p=>p.name===person.name);if(!person){overlay.remove();return;}
          if(refreshCompany)refreshCompany();
          panel.replaceChildren();panel.classList.add('pay-detail');
          const head=elem('div',null,'pay-detail-head');head.append(elem('span',shortDate(data.start)+' – '+shortDate(data.end)),
            elem('strong',format(key,person.totals)));
          panel.append(head);
          const tabs=elem('div',null,'pay-actions');
          const salary=person.pay_basis==='salary';
          if(key==='gross')tabs.append(button(salary?'Edit salary':'Edit wage',()=>editSetting(person,salary?'salary':'wage',render)));
          tabs.append(button('Employee CSV',()=>exportReport(person.name)));
          if(isBank(key) || key==='pto')tabs.append(button('Set opening balance',()=>editSetting(person,'opening_balance',render)),button('Edit accrual',()=>editSetting(person,'accrual',render)),
            button('Adjust PTO',()=>editSetting(person,'pto_adjustment',render)));
          if(key==='ot')tabs.append(button('Adjust OT',()=>editSetting(person,'ot_adjustment',render)));
          if(Number(person.totals.sick_days) && key!=='sick_days')tabs.append(button('Sick days · '+person.totals.sick_days,()=>personal(person,'sick_days')));
          panel.append(tabs);
          if(isBank(key)) {
            const bank=person.pto_bank_detail;
            panel.append(elem('h4','PTO through '+shortDate(data.asof)),
              line(bank.opening_date?'Opening · '+shortDate(bank.opening_date):'Opening · date needed',bank.opening_recorded?hours(person.opening):'0 h · no opening balance entered'),
              line('Credits earned','+ '+hours(bank.earned)),
              line('Bank adjustments',(bank.adjustments>=0?'+ ':'− ')+hours(Math.abs(bank.adjustments))),
              line('Approved PTO used','− '+hours(bank.used)),
              line('Available PTO',hours(person.totals.balance)));
            if(Number(person.totals.pto_shortfall))panel.append(line('Used above recorded balance',hours(person.totals.pto_shortfall)));
            panel.append(line('Credit on the 1st and 15th',hours(person.accrual)));
            if(person.accrual_needs_date)panel.append(elem('p','Set an effective date in Edit accrual to start automatic credits.','pay-warning'));
            const history=elem('details');history.append(elem('summary','Accrual settings'));
            for(const r of person.settings.accrual||[])history.append(line(shortDate(r.date),hours(r.value)+' / credit'));
            for(const r of person.settings.opening_balance||[])history.append(line(shortDate(r.date)+' · Opening '+hours(r.value),[r.actor,r.reason].filter(Boolean).join(' · ')));
            panel.append(history);
            const list=key==='balance'?person.events:person.events.filter(e=>e.date>=data.start && (key==='accrued'?e.kind==='Accrual':e.kind.startsWith('PTO')||e.kind.startsWith('Approved')));
            for(const event of [...list].reverse()){
              panel.append(line(shortDate(event.date)+' · '+event.kind,(event.hours>0?'+':'')+hours(event.hours)+' · '+hours(event.balance)+' available'+(Number(event.pto_shortfall)?' · '+hours(event.pto_shortfall)+' used above balance':'')));
            }
            if(key==='used')for(const r of person.prior_usage||[])panel.append(line(shortDate(r.date)+' · '+r.kind,hours(-r.hours)+' · outside dated bank'));
            const earlier=key==='accrued' ? person.prior_accrual||[] : [];
            for(const r of [...earlier].reverse())panel.append(line(shortDate(r.date)+' · Accrual','+'+hours(r.hours)+' · included in closing balance'));
            if(!list.length && !earlier.length && !(key==='used'&&person.prior_usage?.length))panel.append(elem('p','No entries.','hint'));
            return;
          }
          if(key==='rollup'){
            for(const r of person.rolls)panel.append(line([shortDate(r.date),r.job_number,r.customer,r.location].filter(Boolean).join(' · '),hours(r.hours)));
            if(!person.rolls.length)panel.append(elem('p','No completion forms.','hint'));return;
          }
          if(key==='gross'){
            if(salary || person.salary_periods?.length){
              panel.append(line('Salary per half-month',money(person.salary_rate)));
              for(const part of person.salary_periods)panel.append(line(shortDate(part.start)+' – '+shortDate(part.end),money(part.pay)));
              const history=elem('details');history.append(elem('summary','Salary history'));
              for(const rate of [...(person.settings.salary||[])].reverse()){
                history.append(line(shortDate(rate.date),money(rate.value)+' per half-month'),elem('p',[rate.actor,rate.reason].join(' · ')));
              }
              if(history.children.length>1)panel.append(history);
            }
            if(!salary || person.days.some(d=>d.rate!=null))panel.append(wageHistory(person.profile,person.settings.wage_changes));
          }
          if(key==='ot' && Number(person.legacy_ot))panel.append(line('Undated OT adjustment · excluded from gross',hours(person.legacy_ot)));
          let shown=0;
          for(const day of [...person.days].reverse()){
            const showAbsence=day.sick?.length && ['gross','timecards','sick_days'].includes(key);
            if(!showAbsence && (key==='gross' && day.salaried || (key==='timecards' ? !day.cards.length : key!=='gross' && !Number(day[key]) && !(key==='worked' && day.review))))continue;
            shown++;
            const section=elem('section',null,'pay-day'), head=elem('div',null,'pay-day-head');
            head.append(elem('h4',shortDate(day.date)));
            if(key==='gross')head.append(elem('strong',day.unpriced?'Wage needed':money(day.gross)));
            section.append(head);
            for(const s of day.sick||[]){section.append(line('Out sick · '+s.status,s.requested_pto?hours(s.requested_pto)+' PTO requested for '+shortDate(s.start)+(s.end!==s.start?' – '+shortDate(s.end):''):'No PTO'));
              if(s.source!=='timecard' && ['timecards','sick_days'].includes(key)){
                const edit=elem('details');edit.append(elem('summary','Edit PTO for this absence'));
                const {wrap,input}=inputField('Total PTO hours for this absence','number',Number(s.requested_pto));input.min='0';input.step='0.25';
                edit.append(wrap,button('Save PTO',async()=>{
                  if(!input.reportValidity() || input.value==='')return;
                  edit.inert=true;
                  try{await api(base+'/sick/'+encodeURIComponent(s.id)+'/pto',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({hours:Number(input.value),revision:s.revision})});await refresh();render();}
                  catch(error){alert(error.message);}finally{edit.inert=false;}
                }));section.append(edit);
              }
            }

            for(const [category,mult] of Object.entries(factors)){
              if(key!=='gross' || !Number(day[category]))continue;
              const rate=day.rate==null?'Wage needed':money(day.rate)+(mult!==1?' × '+mult:'')+' = '+money(day[category+'_pay']);
              section.append(line(labels[category],hours(day[category])+' × '+rate));
            }
            if(Number(day.ot_adjustment))section.append(line('OT adjustment',hours(day.ot_adjustment)));
            if(key==='gross' && day.meal_note)section.append(elem('p',day.meal_note,day.meal_review?'pay-warning':'hint'));
            if(day.week_review)section.append(elem('p','Review workweek overtime.','pay-warning'));
            const suggested=day.cards.reduce((sum,c)=>sum+Number(c.suggested_double_time_hours||0),0);
            if(key==='gross' && suggested>0)section.append(line('Hours over 12',hours(suggested)));
            if(['gross','pto'].includes(key))for(const l of day.leave)section.append(line('Approved PTO · '+shortDate(l.start)+(l.end!==l.start?' – '+shortDate(l.end):''),hours(l.hours)));
            for(const c of day.cards.filter(c=>key==='pending'?!c.supervisor_approved:key==='approved'?c.supervisor_approved:key==='review'?c.hours_review:true)){
              const row=elem('div',null,'pay-source'),range=timeRange(c.start_time,c.end_time);
              row.append(elem('strong',range || 'Timecard'),elem('span',c.supervisor_approved?'Approved':'Pending'));
              const detail=c.pay_detail;
              if(key!=='gross' && detail){
                row.append(elem('span',Object.entries(detail.lines).map(([kind,v])=>labels[kind]+' '+hours(v.hours)).join(' · ')));
                if(c.meal_note)row.append(elem('span',c.meal_note,c.meal_review?'pay-warning':'hint'));
              }
              if(key==='gross' && detail){
                const cost=button(detail.gross==null?'Review pay':money(detail.gross),()=>drawer(range||'Timecard pay',panel=>{
                  panel.append(line('Shift',range),line('Elapsed',detail.elapsed_minutes+' min'),line('Meals',detail.meal_minutes+' min'),line('Worked',detail.worked_minutes+' min'));
                  for(const [k,v] of Object.entries(detail.lines))panel.append(line(labels[k],hours(v.hours)+' × '+(day.rate==null?'Wage needed':money(day.rate))+(factors[k]!==1?' × '+factors[k]:'')+(v.amount==null?'':' = '+money(v.amount))));
                  if(detail.gross!=null)panel.append(line('Timecard gross',money(detail.gross)));
                }),'pay-rate');
                row.append(cost);
              }
              if(c.lunch_taken)row.append(elem('span','Lunch '+timeRange(c.lunch_start,c.lunch_end)));
              if(c.second_meal==='taken')row.append(elem('span','Second meal '+timeRange(c.second_meal_start,c.second_meal_end)));
              if(c.hours_issue)row.append(elem('span',c.hours_issue,'pay-warning'));
              if(c.notes)row.append(elem('span',c.notes));
              const controls=elem('div',null,'pay-actions');controls.append(button('Open timecard',()=>editCard(c,async()=>{await refresh();render();})));
              const pay=elem('select'),weekend=[0,6].includes(new Date(day.date+'T12:00:00').getDay());
              pay.setAttribute('aria-label','Shift pay basis');
              pay.add(new Option('Standard daily calculation','standard'));
              pay.add(new Option('Time and a half','overtime'));
              pay.value=c.pay_basis||'standard';
              const saveRate=async approved=>{
                controls.inert=true;
                try{
                  await api(base+'/timecards/'+encodeURIComponent(c.id)+'/pay-basis',{method:'PUT',headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({basis:pay.value,revision:(c.pay_basis_version||'')+'|'+(c.updated_at||''),approved})});
                  await refresh();render();
                }catch(error){alert(error.message);}finally{controls.inert=false;}
              };
              const approve=button(c.supervisor_approved?'Reopen':'Approve',()=>saveRate(!c.supervisor_approved));
              const payLabel=elem('label',weekend?'Weekend rate review ':'Shift rate ');payLabel.append(pay);
              controls.append(payLabel,button('Save rate',()=>saveRate()));
              controls.append(approve);row.append(controls);section.append(row);
            }
            if(key!=='gross' && day.jobs?.length){
              const jobs=elem('div',null,'pay-actions');jobs.append(elem('strong','Completed jobs'));
              for(const job of day.jobs){
                const link=button([job.job_number&&'#'+job.job_number,job.customer,job.rollup&&'Roll Up'].filter(Boolean).join(' · '),
                  ()=>document.dispatchEvent(new CustomEvent('moses-open-pds-job',{detail:{job_id:job.id,trigger:link}})));
                jobs.append(link);
              }
              section.append(jobs);
            }
            panel.append(section);
          }
          if(!shown && !(key==='gross' && salary))panel.append(elem('p',key==='timecards' && salary?'Salaried · No timecards in this period.':'No entries in this period.','hint'));
        }
        render();
      });
    }
    function company(key){
      drawer('PDS · '+labels[key],(panel,overlay)=>{
        panel.classList.add('pay-detail');
        function renderCompany(){
          if(!data || !overlay.isConnected)return;
          const period=key==='balance'?'Available through '+shortDate(data.asof):shortDate(data.start)+' – '+shortDate(data.end);
          panel.replaceChildren(line(period,format(key,data.totals)));
          if(key==='balance' && Number(data.totals.pto_shortfall))panel.append(line('Used above individual balances',hours(data.totals.pto_shortfall)));
          const people=['review','pending','approved'].includes(key)?data.people.filter(p=>p.totals[key]>0):data.people;
          for(const p of people){
            const row=button('',()=>personal(p,key,renderCompany),'pay-employee-link');
            row.append(elem('span',p.name),elem('strong',format(key,p.totals)+
              (key==='balance' && Number(p.totals.pto_shortfall)?' · '+hours(p.totals.pto_shortfall)+' over bank':'')));
            panel.append(row);
          }
        }
        renderCompany();
      });
    }
    function draw() {
      const grid=elem('div',null,'pay-summary');
      for(const key of ['gross','worked','ot','dt','accrued','balance','pending',...(Number(data.totals.meal_review)?['meal_review']:[])])grid.append(tile(key,data.totals,()=>company(key)));
      content.append(grid);
      if(Number(data.totals.unpriced) || Number(data.totals.review) || Number(data.totals.week_review)){
        const msgs=[];if(Number(data.totals.unpriced)) msgs.push('Work dates missing wage · '+data.totals.unpriced);
        if(Number(data.totals.week_review))msgs.push('Workweek OT review · '+data.totals.week_review);
        if(msgs.length)content.append(elem('p',msgs.join('   /   '),'pay-warning'));
        if(Number(data.totals.review))content.append(button('Timecard hours to check · '+data.totals.review,()=>company('review'),'pay-issue-link'));
      }
      const empHeading=elem('div',null,'pay-heading');empHeading.append(elem('h3','Employees'));
      const search=elem('input',null,'input pay-search');search.type='search';search.placeholder='Find employee';search.setAttribute('aria-label','Find employee');empHeading.append(search);
      content.append(empHeading);const list=elem('div',null,'pay-list');content.append(list);
      function filter(){
        list.replaceChildren();
        const people=data.people.filter(p=>p.name.toLowerCase().includes(search.value.trim().toLowerCase()))
          .sort((a,b)=>Number(Boolean(b.days.length||b.rolls.length))-Number(Boolean(a.days.length||a.rolls.length))||a.name.localeCompare(b.name));
        for(const p of people){
          const card=elem('article',null,'pay-person'),heading=elem('div',null,'pay-heading');
          const name=button(p.name,()=>personal(p,'timecards'),'pay-name');
          name.setAttribute('aria-haspopup','dialog');
          card.onclick=event=>{if(!event.target.closest('button,a,input,select'))name.click();};
          const salary=p.pay_basis==='salary';
          const rate=salary?'Salary · '+money(p.salary_rate)+'/half-month':p.rate==null?'Set wage':money(p.rate)+'/h';
          const weekendCards=p.days.reduce((count,day)=>count+([0,6].includes(new Date(day.date+'T12:00:00').getDay())?day.cards.filter(c=>!c.supervisor_approved && Number(c.pay_detail?.worked_minutes)).length:0),0);
          heading.append(name);
          if(weekendCards)heading.append(button('Review weekend rate · '+weekendCards,()=>personal(p,'pending'),'pay-rate'));
          heading.append(button(rate,()=>editSetting(p,salary?'salary':'wage',()=>{}),'pay-rate'));
          card.append(heading,button('Opening PTO · '+(p.pto_bank_detail.opening_recorded?hours(p.opening):'unset')+' · '+(p.pto_bank_detail.opening_date?shortDate(p.pto_bank_detail.opening_date):'date needed'),()=>personal(p,'balance'),'pay-rate'));const blocks=elem('div',null,'pay-tiles');
          const keys=salary?['gross','accrued','used','balance']:['gross','regular','ot','dt','holiday','pto','accrued','used','balance','rollup','approved','pending'];
          if(salary && (p.totals.approved || p.totals.pending))keys.push('approved','pending');
          for(const key of keys)
            blocks.append(tile(key,p.totals,()=>personal(p,key),true));
          card.append(blocks);list.append(card);
        }
        if(!people.length)list.append(elem('p','No employees.','hint'));
      }
      search.oninput=filter;filter();
    }
    for(const control of [period,month.input])control.onchange=dates;
    for(const control of [start.input,end.input])control.onchange=refresh;
    dates();
  }
  window.PDSPayroll={mount,wageEditor};
})();
