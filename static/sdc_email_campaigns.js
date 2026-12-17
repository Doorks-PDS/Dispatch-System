/* Private SDC campaign desk, opened from the Atlas inbox or Atlas chat. */
window.SdcEmailCampaigns = async function ({sheet, button, el, fetchJSON, view}) {
  const {d,body,status}=sheet('Email campaigns');
  d.classList.add('atlas-campaign-desk');
  const tabs=el('nav','','atlas-mail-actions'), content=el('section','','campaign-content');
  tabs.setAttribute('aria-label','Campaign tools');
  body.append(tabs,content);
  let data, writing, connection, tab=view==='research'?'Research':'Campaigns', epoch=0;
  const api='/sdc/advertising';
  async function req(path,method='GET',value) {
    try {
      return await fetchJSON(api+path,{method,headers:{'Content-Type':'application/json'},
        ...(value===undefined?{}:{body:JSON.stringify(value)})});
    } catch(error) {
      if(/<(?:!doctype|html)\b/i.test(error.message))
        throw new Error('Atlas is temporarily unavailable. Your entries are still here. Try again in a moment.');
      throw error;
    }
  }
  const row=(...nodes)=>{const wrap=el('div','','atlas-mail-actions');wrap.append(...nodes);return wrap;};
  function act(label,fn,primary=false) {
    const b=button(label,async()=>{
      b.disabled=true;status.textContent='';
      try {await fn();} catch(err){if(d.open)status.textContent=err.message;}
      finally {b.disabled=false;}
    },primary);return b;
  }
  function field(host,label,tag='input',value='') {
    const wrap=el('label',label),input=el(tag);input.value=value;wrap.append(input);host.append(wrap);return input;
  }
  function options(input,items,choice) {
    input.replaceChildren(...items.map(([id,title])=>new Option(title,id)));
    if(choice)input.value=choice;
  }
  function link(title,url) {
    const a=el('a',title);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;
  }
  function render() {
    epoch++;content.replaceChildren();tabs.replaceChildren();status.textContent='';
    for(const name of ['Campaigns','Research','Writing settings','Sender & audience']) {
      const b=act(name,()=>{tab=name;render();});
      b.setAttribute('aria-pressed',String(name===tab));tabs.append(b);
    }
    if(tab==='Research')researchView();
    else if(tab==='Sender & audience')setup();
    else if(tab==='Writing settings')writingSettings();
    else campaignList();
  }
  async function refresh() {
    [data,writing]=await Promise.all([req(''),req('/writing-settings')]);
    if(d.open)render();
  }
  function campaignList() {
    content.append(row(el('h3','Email campaigns'),act('New campaign',()=>editor(),true)));
    if(!data.drafts.length)content.append(el('p','Choose an offer and draft an email for your audience.'));
    for(const item of data.drafts) {
      const card=el('article','','campaign-card');
      card.append(el('strong',item.subject),el('small',item.state+(item.recipients?' · '+item.recipients+' reviewed recipients':'')));
      if(item.state==='Draft')card.append(row(act('Edit draft',()=>editor(item)),act('Review send',()=>review(item))));
      else card.append(act('Check delivery',async()=>{await req('/drafts/'+item.id+'/status','POST');await refresh();}));
      content.append(card);
    }
  }
  async function loadConnection() {
    connection=await req('/connection');return connection;
  }
  function editor(item,reportId='',demo=null) {
    const mine=++epoch;content.replaceChildren();status.textContent='';
    content.append(el('h3',item?'Edit campaign':'New campaign'));
    const form=el('div','','campaign-fields');content.append(form);
    const template=field(form,'Campaign offer','select');
    options(template,[['','Blank draft'],...Object.keys(data.templates).map(k=>[k,k])]);
    template.value=item?.offer ?? writing.settings.offer;
    if(reportId && /\bdoors?\b/i.test(data.reports.find(r=>r.id===reportId)?.query||''))template.value='Door service software';
    if(demo)template.value=demo.offer;
    const brief=demo?(demo.walkthrough+' Close with this question: '+demo.question).slice(0,600):'';
    const direction=field(form,'Audience and what to highlight','textarea',item?.direction||brief);
    direction.maxLength=600;direction.placeholder='Independent door shops. Show how completion notes become an invoice.';
    const report=field(form,'Research to use','select');
    const selectedReport=reportId||item?.report_id||'';
    const reports=data.reports.filter(r=>r.state==='Ready').map(r=>[r.id,r.query+' · '+when(r.created)]);
    if(selectedReport&&!reports.some(([id])=>id===selectedReport))reports.push([selectedReport,'Previously saved report']);
    options(report,[['','No report'],...reports],selectedReport);
    const subject=field(form,'Subject','input',item?.subject||''), message=field(form,'Message','textarea',item?.body||'');
    const generate=act('Draft with Atlas',async()=>{
      if(!template.value){template.focus();status.textContent='Choose an offer first.';return;}
      const before=[subject.value,message.value],offer=template.value,brief=direction.value,source=report.value;
      if((before[0]||before[1])&&!confirm('Replace the subject and message in this editor?'))return;
      status.textContent='Drafting…';
      const copy=await req('/compose','POST',{offer,direction:brief,report_id:source});
      if(!d.open||epoch!==mine)return;
      if(subject.value!==before[0]||message.value!==before[1]||template.value!==offer||direction.value!==brief||report.value!==source){
        status.textContent='Your edits were kept. Draft again to use the latest changes.';return;
      }
      subject.value=copy.subject;message.value=copy.body;
      status.textContent=copy.generated?'Atlas draft ready to edit.':'AI drafting was unavailable. Starter copy is ready to edit.';
    },true);
    form.insertBefore(generate,subject.parentElement);
    const audience=field(form,'Opted-in audience','select');
    const postal=field(form,'Business mailing address in footer','input',item?.address||data.address);
    const drawSegments=()=>{const list=(connection?.segments||[]).map(s=>[s.id,s.name]);
      if(item?.segment&&!list.some(v=>v[0]===item.segment))list.push([item.segment,'Saved audience · check connection']);
      options(audience,[['','Choose an audience'],...list],item?.segment);};
    drawSegments();
    if(!connection)loadConnection().then(()=>{if(d.open&&epoch===mine)drawSegments();}).catch(e=>{if(d.open&&epoch===mine)status.textContent=e.message+' You can still save a draft.';});
    content.append(row(act('Save draft',async()=>{
      await req('/drafts'+(item?'/'+item.id:''),item?'PUT':'POST',
        {subject:subject.value,body:message.value,address:postal.value,segment:audience.value,version:item?.version||0,
          offer:template.value,direction:direction.value,report_id:report.value});
      if(!d.open||epoch!==mine)return;
      tab='Campaigns';await refresh();status.textContent='Draft saved.';
    },true),act('Back',render)));
  }
  function writingSettings(){
    const form=el('div','','campaign-fields');content.append(form);
    const offer=field(form,'Default campaign offer','select');
    options(offer,Object.keys(data.templates).map(k=>[k,k]),writing.settings.offer);
    const voice=field(form,'How Atlas should write','textarea',writing.settings.voice);voice.maxLength=450;
    const invitation=field(form,'How to close the email','textarea',writing.settings.invitation);invitation.maxLength=220;
    form.append(act('Save writing settings',async()=>{
      writing=await req('/writing-settings','PUT',{offer:offer.value,voice:voice.value,invitation:invitation.value,revision:writing.revision});
      render();status.textContent='Writing settings saved.';
    },true));
    const versions=writing.history.filter(h=>h.revision<writing.revision);
    if(versions.length){
      const prior=field(form,'Earlier settings','select');
      options(prior,versions.map(r=>[String(r.revision),r.revision?'Version '+r.revision+' · '+r.actor:'Original defaults']));
      form.append(act('Restore earlier settings',async()=>{
        writing=await req('/writing-settings/restore','POST',{revision:writing.revision,restore:Number(prior.value)});
        render();status.textContent='Earlier settings restored.';
      }));
    }
  }
  async function review(item) {
    const mine=++epoch;
    const preview=await req('/drafts/'+item.id+'/preview','POST');if(!d.open||epoch!==mine)return;
    content.replaceChildren(el('h3','Review campaign'),el('strong',preview.subject),
      el('small','From '+preview.sender+' · '+preview.segment+' · '+preview.count+' subscribed'),
      el('p',preview.body,'campaign-message'),el('small','Advertisement from Saddleback Design Co., LLC. You are receiving this because you signed up for Atlas marketing emails.'),
      el('small',preview.address+' · Unsubscribe'));
    const examples=el('details');examples.append(el('summary','Reviewed recipients'+(preview.count>10?' (first 10)':'')),el('p',preview.sample.join(', ')));
    content.append(examples,row(act('Approve and send to '+preview.count,async()=>{
      await req('/drafts/'+item.id+'/send','POST',{token:preview.token});await refresh();status.textContent='Campaign submitted to Resend.';
    },true),act('Back',render)));
  }
  const scheduleOptions=[['Manual','On demand'],['Daily','Daily at 7 AM Pacific'],['Weekly','Mondays at 7 AM Pacific']];
  const when=ts=>new Date(ts*1000).toLocaleString('en-US',{timeZone:'America/Los_Angeles',dateStyle:'medium',timeStyle:'short'})+' PT';
  function researchView() {
    content.append(el('h3','Business research'));
    const fields=el('div','','campaign-fields');
    const brief=field(fields,'Describe the businesses to find','textarea');
    brief.placeholder='Company names or the trade and region to research';
    const presets=row();
    for(const [name,query] of Object.entries(data.research_presets||{}))
      presets.append(act(name,()=>{brief.value=query;brief.focus();}));
    fields.prepend(presets);
    const cadence=field(fields,'Report frequency','select');options(cadence,scheduleOptions);
    content.append(fields,row(act('Save research brief',async()=>{await req('/briefs','POST',{query:brief.value,cadence:cadence.value});await refresh();},true)));
    for(const brief of data.briefs){
      const card=el('article','','campaign-card'),freq=field(card,'Frequency for '+brief.query,'select');
      options(freq,scheduleOptions,brief.cadence);
      card.prepend(el('strong',brief.query));
      if(brief.next_run)card.append(el('small','Next report · '+when(brief.next_run)));
      card.append(row(act('Run report',async()=>{status.textContent='Researching business websites…';await req('/briefs/'+brief.id+'/run','POST');await refresh();}),
        act('Save frequency',async()=>{await req('/briefs/'+brief.id+'/schedule','PUT',{cadence:freq.value});await refresh();})));
      content.append(card);
    }
    if(data.reports.length)content.append(el('h3','Recent reports'));
    for(const report of data.reports){
      const box=el('details','','campaign-card');
      box.append(el('summary',report.query+' · '+(report.state==='Failed'?'Failed':report.results.length+' businesses')+' · '+when(report.created)));
      if(report.detail)box.append(el('p',report.detail));
      for(const [index,lead] of report.results.entries()){
        const entry=el('article','','campaign-result');
        entry.append(el('strong',lead.company),el('span',lead.fit),el('small',lead.email||'No published business email found'),link('View source',lead.source));
        const details=el('details'),caption=el('summary','View demo brief');
        function showDemo(demo,open=false){
          details.replaceChildren(caption,el('p',demo.walkthrough),el('strong','Ask the shop'),el('p',demo.question),
            act('Use demo in a campaign',()=>editor(null,report.id,demo)));
          details.open=open;entry.append(details);
        }
        if(report.demos?.[index])showDemo(report.demos[index]);
        else {
          const prepare=act('Prepare demo brief',async()=>{
            status.textContent='Preparing a demo for '+lead.company+'…';
            const demo=await req('/reports/'+encodeURIComponent(report.id)+'/companies/'+index+'/demo','POST');
            (report.demos??={})[index]=demo;
            if(!d.open||!entry.isConnected)return;
            prepare.remove();showDemo(demo,true);status.textContent='Demo brief saved for '+lead.company+'.';
          });
          entry.append(prepare);
        }
        box.append(entry);
      }
      if(report.results.length)box.append(row(act('Draft campaign from report',()=>editor(null,report.id),true),act('Export report CSV',()=>exportReport(report))));
      content.append(box);
    }
  }
  function exportReport(report){
    const quote=v=>'"'+(/^[\s]*[=+@-]/.test(v)?"'":'')+v.replaceAll('"','""')+'"';
    const csv=[['Business','Published email','Fit','Source'],...report.results.map(r=>[r.company,r.email,r.fit,r.source])].map(r=>r.map(quote).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'})),a=el('a');
    a.href=url;a.download='atlas-business-research-'+report.id.slice(0,8)+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function setup(){
    const mine=epoch;
    const indicator=el('p','Checking sender and audiences…');content.append(el('h3','Campaign sender'),el('strong',data.sender),indicator,
      link('Manage sending domains in Resend','https://resend.com/domains'));
    const dns=el('section','','campaign-card');
    async function showDns(verify){
      const r=await req('/sender/dns'+(verify?'?verify=true':''),'POST');
      if(!d.open||epoch!==mine)return;
      dns.replaceChildren(el('strong',r.domain+' · '+r.status));
      for(const record of r.records)dns.append(el('div',[record.type,record.name,record.priority,record.value].filter(v=>v!=null&&v!=='').join(' · ')));
      dns.append(act('Recheck DNS',()=>showDns(true)));
    }
    dns.append(act('Get sender DNS records',()=>showDns(false)));content.append(dns);
    if(data.forward_to)content.append(el('small','For replies in Atlas Center, forward the campaign address to '+data.forward_to+'.'));
    const area=el('div','','campaign-fields');content.append(area);
    function draw(c){
      indicator.textContent=c.verified?'Sending domain verified.':'Sending domain needs verification in Resend.';
      area.replaceChildren(el('h3','Opted-in audiences'));
      const name=field(area,'New audience name');
      area.append(act('Create audience',async()=>{await req('/audiences','POST',{name:name.value});render();}));
      if(c.segments.length){
        const segment=field(area,'Audience','select');options(segment,c.segments.map(s=>[s.id,s.name]));
        const email=field(area,'Subscriber email');email.type='email';
        const permission=field(area,'Where and when did they opt in?');
        area.append(act('Add subscribed contact',async()=>{await req('/audiences/'+segment.value+'/subscribers','POST',
          {email:email.value,permission:permission.value});email.value='';permission.value='';status.textContent='Subscriber saved.';}));
      }
      area.append(link('Manage contacts or import a subscriber list in Resend','https://resend.com/audience'));
    }
    loadConnection().then(c=>{if(d.open&&epoch===mine)draw(c);}).catch(err=>{if(d.open&&epoch===mine)indicator.textContent=err.message;});
  }
  try{await refresh();}catch(err){status.textContent=err.message;}
};
