window.PdsSalesTax = (() => {
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const money = value => Number(value).toLocaleString('en-US', {style:'currency',currency:'USD'});
  const label = (name, control) => {
    const node = el('label',name);
    node.append(control);
    return node;
  };
  function field(type, value) {
    const node = el('input');
    node.type=type;node.value=value;node.className='input';return node;
  }
  function sourceCard(row) {
    const item=el('article'),title=el('strong',row.kind+' · '+(row.number||row.reference||'No invoice reference'));
    item.append(title,el('span',[row.date,row.customer,row.job_number&&'Job #'+row.job_number].filter(Boolean).join(' · ')));
    if(row.ledger_source)item.append(el('small',row.ledger_source+' receivable'));
    if(row.city_reason)item.append(el('small',[row.city_hint,row.city_reason].filter(Boolean).join(' · ')));
    if(row.rate!=='' && row.rate!=null)item.append(el('small','Recorded rate '+row.rate+'%'));
    if(row.tax_exemption)item.append(el('small','Recorded exemption: '+row.tax_exemption));
    if(row.reference)item.append(el('small','Payment reference '+row.reference));
    if(row.address)item.append(el('small',row.address));
    const amounts=[['Receivables tax',row.ar_billed_tax],['Taxable',row.taxable],['Exempt sales',row.exempt_sales],['Invoice tax',row.invoice_tax],['Saved tax',row.saved_invoice_tax],
                   ['Estimated tax',row.estimate_tax],['Payment',row.payments],['Tax share',row.payment_tax_share]];
    item.append(el('span',amounts.filter(([,v])=>v!==undefined).map(([k,v])=>k+' '+money(v)).join(' · ')));
    if(row.status)item.append(el('small',row.status));
    if(row.filename) {const link=el('a','View document','btn pds-source-link');link.href='/documents/download/'+encodeURIComponent(row.filename)+'?inline=1';link.target='_blank';link.rel='noopener';item.append(link);}
    return item;
  }
  function mount(host, api, month, unlock, initial = {}, unlockPayments, admin) {
    const section=el('section',undefined,'card pds-tax');
    const form=el('form');
    const period=el('select'); period.setAttribute('aria-label','Period');
    for (const [value, text] of [['month','Month'],['year','Year'],['all','All time'],['range','Date range']]) period.add(new Option(text,value));
    period.value=initial.period||'month';
    const m=field('month',initial.month||month),y=field('number',initial.year||month.slice(0,4));
    y.min='1';y.max='9999';
    const from=field('date',initial.start||month+'-01'), through=field('date',initial.end||month+'-01');
    const fields={month:[label('Month',m)], year:[label('Year',y)],range:[label('From',from),label('Through',through)]};
    form.append(label('Period',period),...Object.values(fields).flat());
    const csv=el('a','Export CSV','btn');csv.hidden=true;
    form.append(csv);
    const content=el('div');
    const top=el('header'), lock=el('button','Lock','btn');
    lock.type='button';lock.hidden=true;
    lock.onclick=async()=>{
      lock.disabled=true;
      try {await api('/pds-office-reports/lock',{method:'POST'});await load();}
      catch(error){content.prepend(el('p',String(error.message||error),'hint'));}
      finally{lock.disabled=false;}
    };
    top.append(el('h3','Sales Tax'),lock);
    section.append(top,form,content);host.replaceChildren(section);
    let serial=0;
    function render(data) {
      const summary=el('div',undefined,'pds-tax-metrics');
      const metrics=[['Receivables sales tax billed','ar_billed_tax'],['Tax on issued Doorks documents','invoice_tax'],['Taxable invoice lines before tax','taxable'],
                     ['Tax on unissued Doorks invoices','saved_invoice_tax'],['Projected tax on estimates','estimate_tax']];
      if(Number(data.totals.exempt_sales)) metrics.push(["Exempt sales invoiced","exempt_sales"]);
      if(data.payments_visible) metrics.push(['Payments recorded','payments'],['Estimated tax share of payments','payment_tax_share']);
      for (const [name,key] of metrics) {
        const cell=el('button',undefined,'pds-tax-total');
        cell.type='button'; cell.setAttribute('aria-haspopup','dialog');
        cell.append(el('span',name),el('strong',money(data.totals[key])));
        cell.onclick=()=>window.PDSOfficePanels(name,panel=>{
          panel.classList.add('pds-tax');
          const rows=data.rows.filter(row=>Object.hasOwn(row,key) && Number(row[key])!==0);
          panel.append(el('h4',money(data.totals[key])+' · '+rows.length+(rows.length===1?' contributing record':' contributing records')));
          if(!rows.length)panel.append(el('p','No amounts contributed to this total in the selected period.'));
          for(const row of rows){
            const item=sourceCard(row);
            item.prepend(el('strong',money(row[key])));panel.append(item);
          }
        });
        summary.append(cell);
      }
      const notes=el('details',undefined,'pds-report-notes');
      notes.append(el('summary','How these amounts are calculated'),el('p','Taxable invoice lines include anything marked taxable, such as parts and materials. This is billed revenue before tax or cost of goods. Tax billed is the tax on issued invoices. Saved invoices and estimates show potential tax separately. Recorded payments appear by payment date, with the tax share allocated proportionally.','hint'));
      notes.append(el('p','Unissued invoices are saved Doorks documents. The QuickBooks feed supplies posted receivables. A separate QuickBooks draft-tax total is unavailable.','hint'));
      for (const [message,count] of Object.entries(data.warnings||{})) notes.append(el('p',message+' · '+count,'hint'));
      if(!data.payments_visible && admin){
        const payments=el('button','Unlock payment details','btn');
        payments.type='button';payments.onclick=async()=>{if(await unlockPayments())load();};
        notes.append(payments);
      }
      content.replaceChildren(summary,notes);
      const otherReview=data.rows.filter(r=>r.status && r.city!=='Jobsite needs review');
      if(otherReview.length){
        const review=el('details');review.append(el('summary',otherReview.length+' other records need review'));
        for(const row of otherReview){
          const item=el('article');item.append(el('strong',row.kind+' · '+(row.number||row.reference)),
            el('span',[row.date,row.customer,row.status||'Confirm jobsite city'].filter(Boolean).join(' · ')));review.append(item);
        }
        content.append(review);
      }
      const panels=()=>{for(const detail of content.querySelectorAll(':scope > details')){
        const summary=detail.querySelector('summary');const trigger=el('button',null,'btn pds649-report-link');trigger.type='button';
        if(detail.classList.contains('pds-tax-city'))trigger.classList.add('pds-tax-city');
        const title=summary.innerText||summary.textContent;trigger.append(...summary.childNodes);const fields=[...detail.children].filter(n=>n!==summary);
        trigger.onclick=()=>window.PDSOfficePanels(title,panel=>{panel.classList.add('pds-tax');panel.append(...fields);});detail.replaceWith(trigger);
      }};
      content.append(el('h4','By jobsite city'));
      if (!data.rows.length) {content.append(el('p','No records in this period.','hint'));panels();return;}
      const groups=new Map();
      for (const r of data.rows) {
        const key=String(r.city||'Jobsite needs review').normalize('NFKC').trim().replace(/\s+/g,' ').replace(/,\s*(?:CA|California)$/i,'').toLocaleLowerCase();
        if(!groups.has(key))groups.set(key,[]);
        groups.get(key).push(r);
      }
      for(const [,rows] of [...groups].sort(([a],[b])=>a.localeCompare(b))) {
        const details=el('details',null,'pds-tax-city'), header=el('summary');
        const total=key=>rows.reduce((cents,row)=>cents+Math.round(Number(row[key]||0)*100),0)/100;
        header.append(el('strong',rows[0].city),el('span',money(total('ar_billed_tax'))+' receivables tax · '+rows.length+(rows.length===1?' record':' records')));
        details.append(header);
        for (const row of rows) {
          const card=sourceCard(row);
          if(row.city_review_id){
            const edit=el('button','＋ Sales tax','btn');
            edit.type='button';
            edit.onclick=()=>window.PDSOfficePanels('Review jobsite sales tax',(target,overlay)=>{
              target.append(sourceCard(row));
              const editor=el('form'),city=field('text',row.city_hint||''),rate=field('number','');
              const options=el('datalist');options.id='tax-cities-'+row.city_review_id;
              const known=new Map();
              for(const item of data.tax_cities||[]){
                if(/^(No Sales Tax|Default *\/)/i.test(item.city))continue;
                known.set(item.city.toLowerCase(),item);
                options.append(new Option(item.city));
              }
              city.required=true;city.setAttribute('list',options.id);
              rate.step='any';rate.min='0';rate.max='15';
              const update=()=>{const existing=known.get(city.value.trim().toLowerCase());
                rate.value=existing?existing.rate:'';rate.readOnly=!!existing;rate.required=!existing;};
              city.oninput=update;update();
              const lookup=el('a','Verify jobsite rate with CDTFA');lookup.href='https://gis.cdtfa.ca.gov/';
              lookup.target='_blank';lookup.rel='noopener';
              const save=el('button','Save city and group record','btn btn-orange'),status=el('p','');
              status.setAttribute('role','status');save.type='submit';
              editor.append(label('Service city',city),options,label('Business Settings rate (%)',rate),lookup,
                el('p','The rate is saved for future work. This record keeps its original billed tax and exemption.','hint'),save,status);
              if(row.address){
                const verify=el('button','Look up jobsite rate','btn');verify.type='button';
                verify.onclick=async()=>{
                  verify.disabled=true;
                  try{
                    const result=await api('/addresses/pds/service-tax',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({address:row.address})});
                    status.textContent=result.message||('CDTFA current rate: '+result.percent+'% · '+result.address);
                    if(Number.isFinite(result.percent)){
                      const local=String(result.address||'').match(/,\s*([A-Za-z][A-Za-z .'-]+?),\s*(?:CA|California)\b/i);
                      if(!city.value.trim()&&local){city.value=local[1].trim();update();}
                      if(!rate.readOnly)rate.value=result.percent;
                    }
                  }catch(error){status.textContent=error.message;}finally{verify.disabled=false;}
                };
                editor.insertBefore(verify,lookup);
              }
              const existing=el('select');existing.className='input';existing.append(new Option('Choose an existing city',''));
              for(const entry of known.values())existing.append(new Option(entry.city+' · '+entry.rate+'%',entry.city));
              const link=el('button','Link to existing city','btn');link.type='button';link.disabled=true;
              existing.onchange=()=>{link.disabled=!existing.value;};
              link.onclick=()=>{city.value=existing.value;update();editor.requestSubmit();};
              target.append(label('Existing sales-tax city',existing),link,el('h4','Enter a city'),editor);
              editor.onsubmit=async event=>{event.preventDefault();if(save.disabled)return;save.disabled=true;
                try{await api('/pricing/jobsite-tax-review?billed_tax=true',{method:'POST',headers:{'Content-Type':'application/json'},
                  body:JSON.stringify({record:row.city_review_id,city:city.value,rate:Number(rate.value)})});
                  const parent=card.closest('.overlay');overlay.remove();parent?.remove();await load();
                }catch(error){status.textContent=error.message;save.disabled=false;}};
            });
            card.append(edit);
          }
          details.append(card);
        }
        content.append(details);
      }
      panels();
    }
    async function load() {
      const token=++serial;
      for(const [group,nodes] of Object.entries(fields))for(const node of nodes)node.hidden=group!==period.value;
      const query=new URLSearchParams({period:period.value,billed_tax:"true"});
      if(period.value==='month')query.set('month',m.value);
      if(period.value==='year')query.set('year',y.value);
      if(period.value==='range'){query.set('start',from.value);query.set('end',through.value);}
      lock.hidden=true;csv.hidden=true;csv.removeAttribute('href');
      content.replaceChildren(el('p','Loading tax records…','hint'));
      try {
        const data=await api('/pds-office-reports/sales-tax?'+query);
        if(!section.isConnected||serial!==token)return;
        render(data);lock.hidden=false;csv.href='/pds-office-reports/sales-tax.csv?'+query;csv.hidden=false;
      } catch(error) {
        if(!section.isConnected||serial!==token)return;
        content.replaceChildren(el('p',String(error.message||error),'hint'));
        const retry=el('button',/PIN/i.test(String(error))?'Unlock Sales Tax':'Retry','btn');
        retry.type='button';retry.onclick=async()=>{if(!/PIN/i.test(String(error))||await unlock())load();};
        content.append(retry);
      }
    }
    form.onchange=load;form.onsubmit=e=>{e.preventDefault();load();};load();
  }
  return {mount};
})();
