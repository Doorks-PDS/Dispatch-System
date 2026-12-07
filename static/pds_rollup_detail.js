(() => {
  'use strict';
  const make=(tag,text,cls='')=>{const el=document.createElement(tag);el.textContent=text;el.className=cls;return el;};
  const money=value=>Number(value).toLocaleString('en-US',{style:'currency',currency:'USD'});
  const hours=value=>Number(value).toLocaleString('en-US',{maximumFractionDigits:2})+' h';
  function link(title,detail,action){
    const el=make('button','','pay-employee-link rollup-link');el.type='button';el.onclick=action;
    el.append(make('span',title),make('strong',detail));return el;
  }
  function line(title,value){
    const el=make('div','','pay-line');el.append(make('span',title),make('strong',value));return el;
  }
  function report({rows,jobs,month,dateLabel,timeRange,openJob,openTimecard}){
    const total=(items,read)=>items.reduce((sum,row)=>sum+read(row),0);
    const cost=r=>r.hours*r.wage;
    const sources=items=>[...new Set(items.map(r=>r.source))];
    const techs=items=>[...new Set(items.map(r=>r.technician))].sort((a,b)=>a.localeCompare(b));
    const sorted=items=>items.slice().sort((a,b)=>String(b.date).localeCompare(String(a.date)));
    function panel(title,draw){
      window.PDSOfficePanels(title,body=>{
        body.classList.add('pay-detail','rollup-detail');
        body.append(make('p',month,'hint'));draw(body);
      });
    }
    function entries(body,items){
      for(const r of sorted(items)){
        const title=[dateLabel(r.date),r.customer||r.technician,r.job_number&&'#'+r.job_number].filter(Boolean).join(' · ');
        body.append(link(title,r.source+' · '+hours(r.hours),()=>entry(r)));
      }
      if(!items.length)body.append(make('p','No entries this month.','hint'));
    }
    function entry(r){
      panel(r.source+(r.job_number?' · #'+r.job_number:''),body=>{
        const record=r.formRef||r.timecardRef||{};
        for(const [label,value] of [['Date',dateLabel(r.date)],['Technician',r.technician],['Customer',r.customer],
          ['Job number',r.job_number],['Address',r.address],['Door location',r.door_location],['Status',r.status],
          ['Source hours',r.formRef?(record.rollup_adjusted_hours!=null?'Adjusted completion hours':'Completion form · time on site'):'Timecard · shift less recorded lunch'],
          ['Time in / out',timeRange(record.time_in||record.start_time,record.time_out||record.end_time)],
          ['Lunch',r.timecardRef?.lunch_taken?timeRange(record.lunch_start,record.lunch_end):''],
          ['Second meal',r.timecardRef?.second_meal==='taken'?timeRange(record.second_meal_start,record.second_meal_end):''],
          ['Work notes',record.tech_notes||record.notes],['Labor cost',hours(r.hours)+' × '+money(r.wage)+'/h = '+money(cost(r))]]){
          if(value)body.append(line(label,value));
        }
        if(r.jobRef)body.append(link('Open dispatch ticket',r.job_number,()=>openJob(r.jobRef)));
        if(r.timecardRef?.id)body.append(link('Open timecard',dateLabel(r.date),()=>openTimecard(r.timecardRef)));
      });
    }
    function technician(name){
      const items=rows.filter(r=>r.technician===name);
      panel(name+' · Roll Up',body=>{
        body.append(line('Total hours',hours(total(items,r=>r.hours))),line('Labor cost',money(total(items,cost))));
        for(const source of sources(items)){
          const group=items.filter(r=>r.source===source);
          body.append(line(source,hours(total(group,r=>r.hours))+' · '+money(total(group,cost))));
        }
        entries(body,items);
      });
    }
    function jobDetail(job){
      const items=rows.filter(r=>r.jobRef===job);
      panel([job.job_number&&'#'+job.job_number,job.customer||'Roll Up job'].filter(Boolean).join(' · '),body=>{
        body.append(line('Hours',hours(total(items,r=>r.hours))),line('Labor cost',money(total(items,cost))),
          link('Open dispatch ticket',job.job_number||'',()=>openJob(job)));
        entries(body,items);
      });
    }
    function metric(label){
      panel(label,body=>{
        if(label==='Roll Up jobs'){
          for(const job of jobs)body.append(link(job.customer||'Job',job.job_number?'#'+job.job_number:'View details',()=>jobDetail(job)));
          if(!jobs.length)body.append(make('p','No jobs this month.','hint'));return;
        }
        if(label==='Technicians'||label==='Total cost'){
          if(label==='Total cost')body.append(line('Total labor cost',money(total(rows,cost))));
          for(const name of techs(rows)){
            const group=rows.filter(r=>r.technician===name);
            body.append(link(name,hours(total(group,r=>r.hours))+' · '+money(total(group,cost)),()=>technician(name)));
          }
          if(!rows.length)body.append(make('p','No entries this month.','hint'));return;
        }
        if(label==='Total hours'){
          body.append(line('Total hours',hours(total(rows,r=>r.hours))));
          for(const source of sources(rows))body.append(line(source,hours(total(rows.filter(r=>r.source===source),r=>r.hours))));
        }
        entries(body,rows);
      });
    }
    return {metric,entry,technician};
  }
  window.PDSRollUpDetail={report};
})();
