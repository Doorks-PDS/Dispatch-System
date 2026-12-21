/* Accounting Hub figures use saved PDS documents, receipts and ledger entries. */
(() => {
  'use strict';
  const money = cents => (cents / 100).toLocaleString('en-US', {style:'currency', currency:'USD'});
  const cents = value => value == null || String(value).trim() === '' || !Number.isFinite(Number(value))
    ? null : Math.round(Number(value) * 100);
  const element = (tag, text, parent) => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (parent) parent.append(node);
    return node;
  };
  const sourceLabels = {invoices:'Invoice register', receipts:'Receipt register', bills:'Supplier bills',
    payments:'Payment register', receivables:'Manual receivables', desktop:'QuickBooks Desktop'};
  const labels = {
    sales:['Sales before tax','invoices','Subtotal of verified PDS invoices accepted for email delivery, by invoice date.'],
    tax:['Sales tax billed','invoices','Sales tax on those same invoices, by invoice date.'],
    taxable:['Taxable sales','invoices','The portion of invoiced sales marked taxable.'],
    nontaxable:['Nontaxable sales','invoices','The remainder of invoiced sales before tax.'],
    expenses:['Authorized receipt expenses','receipts','Business share of authorized receipts, by receipt date. Personal items are excluded.'],
    bills:['Supplier bills entered','bills','Supplier bills entered in the period, by bill date.'],
    incoming:['Payments received · manual register','payments','Incoming payments by payment date in the manual register.'],
    outgoing:['Payments sent · manual register','payments','Outgoing payments by payment date in the manual register.'],
    qb_ar:['Unpaid on linked QuickBooks invoices','desktop','Latest reported balance on open, linked invoices across all dates.'],
    qb_incoming:['Payments received · QuickBooks','desktop','Payments reported for linked QuickBooks invoices, by payment date.'],
    qb_tax:['PDS tax on QuickBooks-linked invoices','desktop','Calculated in Doorks for linked invoices dated in the period. Some may have been issued outside Doorks.'],
    ar:['Manual receivables outstanding','receivables','Current balances on invoices in the manual receivables register.'],
    ap:['Supplier bills outstanding','bills','Current balances on supplier bills across all dates.']
  };
  function summarize(sources, inPeriod) {
    const totals = {}, entries = [], review = [];
    for (const [metric, [,source]] of Object.entries(labels)) {
      if(source !== 'desktop' || 'desktop' in sources) totals[metric] = sources[source] ? 0 : null;
    }
    if('desktop' in sources && !sources.invoices)totals.qb_tax=null;
    const linkedNumbers=new Set((sources.desktop||[]).map(r=>r.number));
    function include(metric, date, reference, party, value, category = '') {
      const amount = cents(value);
      if (amount === null) {
        review.push([reference, 'Check the saved amount', party, date]);
        return;
      }
      totals[metric] += amount;
      entries.push({metric,date,reference,party,amount,category});
    }
    function dated(date, ref, party) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date || '')) {
        review.push([ref, 'Missing transaction date', party, '']);
        return false;
      }
      return inPeriod(date);
    }
    for (const r of sources.invoices || []) {
      if (!dated(r.date, r.number, r.customer)) continue;
      if(linkedNumbers.has(r.number) && r.calculation_verified)
        include('qb_tax',r.date,r.number,r.customer,r.tax);
      if (!r.calculation_verified || !r.resend_accepted || !r.pdf_verified || !(Number(r.total)>0)) {
        review.push([r.number, (r.needs_review || []).join(' · ') || 'Verify issue status and amount', r.customer, r.date]);
        continue;
      }
      include('sales', r.date, r.number, r.customer, r.subtotal);
      include('tax', r.date, r.number, r.customer, r.tax, r.tax_rate + '%');
      include('taxable', r.date, r.number, r.customer, r.taxable_sales, r.tax_rate + '%');
      include('nontaxable', r.date, r.number, r.customer, r.nontaxable_sales);
    }
    for (const r of sources.receipts || []) {
      if (r.deleted_at || (r.document_type && r.document_type !== 'Receipt')) continue;
      const ref = r.receipt_number || r.id;
      if (!dated(r.date, ref, r.vendor)) continue;
      if (r.authorization_status !== 'Authorized') review.push([ref, 'Receipt awaiting authorization', r.vendor, r.date]);
      else if (cents(r.amount)!==null) {
        const reviewTools=window.PDSReview635 || (typeof module!=='undefined' && module.exports && require('./pds_office_review_635.js'));
        if (!reviewTools?.businessAllocations) {
          review.push([ref,'Reload to verify business and personal allocations',r.vendor,r.date]);
          continue;
        }
        for (const [category, amount] of reviewTools.businessAllocations([r]))
          include('expenses', r.date, ref, r.vendor, amount/100, category);
      } else include('expenses', r.date, ref, r.vendor, r.amount, r.category || 'Other');
    }
    for (const r of sources.bills || []) {
      if (r.status === 'Voided') continue;
      include('ap', '', r.bill_number, r.supplier, r.balance);
      if (dated(r.bill_date, r.bill_number, r.supplier)) include('bills', r.bill_date, r.bill_number, r.supplier, r.amount);
    }
    for (const r of sources.payments || []) {
      if (!dated(r.date, r.reference_id, r.party)) continue;
      if (['received','sent'].includes(r.direction))
        include(r.direction === 'received' ? 'incoming' : 'outgoing', r.date, r.reference_id, r.party, r.amount);
    }
    for(const r of sources.desktop || []){
      if(!r.closed){
        if(r.balance==null)review.push([r.number,'Awaiting balance sync',r.customer,r.invoice_date]);
        else include('qb_ar','',r.number,r.customer,r.balance,'QuickBooks #'+r.qb_number);
      }
      for(const payment of r.payments||[]){
        if(dated(payment.date,r.number,r.customer))include('qb_incoming',payment.date,r.number,r.customer,payment.amount,'QuickBooks #'+r.qb_number);
      }
    }
    for (const r of sources.receivables || []) {
      const total = cents(r.invoice_total), paid = cents(r.paid_amount);
      include('ar', '', r.invoice_number, r.customer,
        total === null || paid === null ? null : Math.max(0,total-paid)/100);
    }
    return {totals, entries, review};
  }
  function download(report, period, missing) {
    const rows = [['Basis','Measure','Date','Reference','Customer or supplier','Category','Amount USD','Review']];
    for (const [key,[label,source]] of Object.entries(labels)) {
      const val = report.totals[key];
      if(val===undefined)continue;
      rows.push([['ar','ap','qb_ar'].includes(key)?'Current balance total':'Period total',label,'','','','',val===null?'':(val/100).toFixed(2),val===null?sourceLabels[source]+' unavailable':'']);
    }
    for (const e of report.entries) rows.push([['ar','ap','qb_ar'].includes(e.metric)?'Current balance':'Period activity',labels[e.metric][0],e.date,e.reference,e.party,e.category,(e.amount/100).toFixed(2),'']);
    for (const [ref,reason,party,date] of report.review) rows.push(['Review','',date,ref,party,'','',reason]);
    for (const source of missing) rows.push(['Unavailable source',sourceLabels[source],'','','','','','Unable to read source']);
    const escape = value => {
      let s = String(value ?? '');
      if (/^\s*[=+@-]/.test(s) && !/^-?\d+\.\d{2}$/.test(s)) s = "'" + s;
      return '"'+s.replaceAll('"','""')+'"';
    };
    const blob = new Blob(['\uFEFF'+rows.map(row=>row.map(escape).join(',')).join('\r\n')+'\r\n'],{type:'text/csv;charset=utf-8'});
    const a=document.createElement('a'); const url=URL.createObjectURL(blob);
    a.href=url; a.download='PDS_accounting_'+period+'.csv'; a.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function periodRange(p) {
    if(p.mode==='year')return [p.year+'-01-01',p.year+'-12-31'];
    if(p.mode==='month'){
      const [year,month]=p.month.split('-').map(Number);
      return [p.month+'-01',p.month+'-'+new Date(year,month,0).getDate()];
    }
    return p.mode==='custom'?[p.start||'',p.end||'']:['',''];
  }
  async function activity(parent,fetchJSON,period,unlock,report) {
    const [start,end]=periodRange(window.__doorksAcctPeriod||{mode:'all'});
    const box=element('section','');parent.prepend(box);
    const get=payroll=>fetchJSON('/accounting/reports/period-activity?'+new URLSearchParams({start,end,payroll}));
    const names={received:'Payments received',sent:'Payments sent',purchases:'Recorded purchases'};
    function show(data){
      if(!parent.isConnected)return;
      box.replaceChildren();
      const bar=element('div','',box);bar.className='pds-report-heading';
      element('h3','Money in and out',bar);
      const button=(host,label,fn)=>{
        const b=element('button',label,host);b.type='button';b.className='btn';b.onclick=fn;return b;
      };
      const amounts=rows=>rows.reduce((sum,e)=>sum+e.amount,0);
      const choose=k=>data.entries.filter(e=>e.metric===k);
      const grid=element('div','',box);grid.className='pds-report-grid';
      function detail(label,rows) {
        window.PDSOfficePanels(label,panel=>{
          if(!rows.length)element('p','No entries for this period.',panel);
          for(const e of rows){
            const item=element('article','',panel);item.className='pds-breakdown-ticket';
            element('strong',[e.party,e.reference].filter(Boolean).join(' · ')||e.category,item);
            element('p',[e.date,e.category,e.employee,e.job,e.reason].filter(Boolean).join(' · '),item);
            if(e.amount!=null)element('strong',money(e.amount),item);
          }
        });
      }
      function tile(host,title,amount,rows) {
        const b=button(host,'',()=>detail(title,rows));b.classList.add('pds-report-tile');
        element('small',title,b);element('strong',money(amount),b);
      }
      const income=choose('received'),out=choose('sent'),cost=choose('purchases');
      tile(grid,names.received,amounts(income),income);
      tile(grid,names.sent,amounts(out),out);
      tile(grid,'Net recorded payments',amounts(income)-amounts(out),[...income,...out.map(r=>({...r,amount:-r.amount}))]);
      element('p','By payment date. Includes manual entries and payments on linked QuickBooks invoices. Only recorded payouts reduce this figure.',box).className='hint';
      if(!data.connected || !data.synced)element('p','⚑ '+(!data.connected?'Desktop is disconnected.':'Desktop bills have not synced.')+' Totals may be incomplete.',box);
      const costs=element('div','',box);costs.className='pds-report-grid';
      tile(costs,names.purchases,amounts(cost),cost);
      const pay=data.payroll;
      if(pay){
        tile(costs,'Estimated gross payroll',pay.amount,pay.breakdown);
        tile(costs,'Purchases + gross payroll',amounts(cost)+pay.amount,[...cost,...pay.breakdown]);
        element('p','Work dates through '+pay.through+' · '+pay.pending+' pending cards · '+pay.unpriced+' days missing wages · '+pay.review+' cards to review. Includes entered salary and pending hours. Employer taxes and benefits require separate records.',box).className='hint';
      }else if(start){
        button(costs,'Include payroll',async e=>{
          const b=e.currentTarget;b.disabled=true;
          try{if(await unlock('Payroll',true)&&box.isConnected)show(await get(true));}
          catch(err){element('p',err.message,box);}
          finally{b.disabled=false;}
        });
      }else element('small','Choose a start date to include payroll.',costs);
      element('p','By purchase date. Includes supplier bills, authorized receipts and business card charges once matched. Orders, transfers and personal charges are excluded. Review flagged items before relying on totals.',box).className='hint';
      for(const [key,title] of [['category','Purchases by category'],['employee','Purchases by employee'],['date','Monthly activity']]){
        const group=element('details','',box);element('summary',title,group);
        const wrap=element('div','',group);wrap.className='pds-report-grid';
        const sets=new Map();
        for(const e of key==='date'?data.entries:cost){
          const name=key==='date'?e.date.slice(0,7)+' · '+names[e.metric]:e[key]||'Unassigned';
          if(!sets.has(name))sets.set(name,[]);
          sets.get(name).push(e);
        }
        for(const name of [...sets.keys()].sort())tile(wrap,name,amounts(sets.get(name)),sets.get(name));
        if(!sets.size)element('p','No activity for this period.',wrap);
      }
      if(data.flags.length)button(box,'⚑ Review activity ('+data.flags.length+')',()=>detail('Review activity',data.flags));
      button(bar,'Export activity CSV',()=>{
        const rows=[['Activity','Date','Name','Reference','Category','Employee','Job','Amount USD','Review']];
        for(const e of [...data.entries,...(pay?.breakdown||[]),...data.flags,...report.entries.filter(r=>r.metric==='tax')]){
          rows.push([e.reason?'Review':names[e.metric]||(e.metric==='tax'?'Sales tax billed':'Estimated gross payroll'),e.date,e.party,e.reference,e.category,e.employee,e.job,e.amount==null?'':(e.amount/100).toFixed(2),e.reason]);
        }
        const quote=v=>{let s=String(v??'');if(/^\s*[=+@-]/.test(s)&&!/^-[0-9]+\.\d\d$/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};
        const url=URL.createObjectURL(new Blob(['\uFEFF'+rows.map(row=>row.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
        const a=document.createElement('a');a.href=url;a.download='PDS_activity_'+period+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1200);
      });
    }
    try{show(await get(false));}
    catch(e){element('p','Combined activity unavailable. '+e.message,box);}
  }
  async function render(host, receipts, fetchJSON, inPeriod, period, unlock) {
    const endpoints = {invoices:'/accounting/reports/invoices', bills:'/accounting-ledger/pds/bills',
      payments:'/accounting-ledger/pds/payments', receivables:'/accounting/receivables', desktop:'/accounting/reports/linked-invoices'};
    const sources = {receipts,desktop:null}, missing = [];
    await Promise.all(Object.entries(endpoints).map(async ([key,url]) => {
      try {
        const data=await fetchJSON(url);
        const rows=key==='invoices'?data.invoices:data.items;
        if ((key==='desktop' && !data.connected) || !Array.isArray(rows)) throw Error('Invalid response');
        sources[key]=rows;
      } catch { missing.push(key); }
    }));
    if (!host.isConnected) return;
    const report=summarize(sources,inPeriod);
    const area=element('section',''); area.className='pds-financial-report';host.prepend(area);
    const head=element('div','',area);head.className='pds-report-heading';
    element('h3','Financial overview',head);
    const csv=element('button','Export report CSV',head);csv.className='btn pds-export';csv.type='button';
    csv.onclick=()=>download(report,period,missing);
    if(missing.length) element('p','Unavailable for this session: '+missing.map(k=>sourceLabels[k]).join(', ')+'.',area).setAttribute('role','status');
    function showMetrics(keys,parent) {
      for (const key of keys) {
        const title=labels[key][0], control=element('button','',parent);
        control.type='button';control.className='btn pds-report-tile';
        element('small',title,control);
        const val=report.totals[key];element('strong',val==null?'Unavailable':money(val),control);
        control.onclick=()=>window.PDSOfficePanels(title,panel=>{
          element('p',labels[key][2],panel);
          const rows=report.entries.filter(e=>e.metric===key);
          if(!rows.length)element('p',val==null?'Source unavailable.':'No entries.',panel);
          for(const row of rows){
            const item=element('article','',panel);item.className='pds-breakdown-ticket';
            element('strong',row.party||row.reference,item);
            element('div',[row.date,row.category].filter(Boolean).join(' · '),item);
            element('p',title+' · '+money(row.amount),item);
            if(['sales','tax','taxable','nontaxable','qb_ar','qb_tax','qb_incoming'].includes(key)){
              const view=element('button',row.reference,item);view.type='button';view.className='pds-tracker-title';
              view.onclick=()=>window.PDSOfficePanels(row.reference,child=>{
                const url='/documents/download/'+encodeURIComponent(row.reference+'.pdf')+'?inline=1';
                const link=element('a','Open PDF',child);link.href=url;link.target='_blank';link.rel='noopener';
                const frame=element('iframe','',child);frame.title=row.reference;frame.src=url;frame.className='pds-tracker-document';
              });
            }else element('small',row.reference,item);
          }
        });
      }
    }
    function section(title, keys, note, parent=area) {
      const section=element('section','',parent);
      element('h4',title,section);
      if(note)element('p',note,section).className='hint';
      const grid=element('div','',section);grid.className='pds-report-grid';
      showMetrics(keys,grid);
      return section;
    }
    function breakdown(parent,title,keys) {
      const details=element('details','',parent);
      element('summary',title,details);
      const grid=element('div','',details);grid.className='pds-report-grid';
      showMetrics(keys,grid);
    }
    if(unlock)await activity(area,fetchJSON,period,unlock,report);
    const issued=section('Invoices issued this period',['sales','tax'],'Based on verified invoices emailed through Doorks, by invoice date.');
    breakdown(issued,'Taxable and nontaxable sales',['taxable','nontaxable']);
    section('Payment registers',['qb_incoming','incoming','outgoing'],'QuickBooks and manual registers can include the same payment.');
    section('Source registers',['expenses','bills'],'These individual registers can overlap. Use Recorded purchases for the combined amount.');
    section('Latest outstanding balances',['qb_ar','ar','ap'],'Balances use the latest saved records across all dates.');
    breakdown(area,'Tax comparison for QuickBooks-linked invoices',['qb_tax']);
    if (report.review.length) {
      const review=element('button','Needs review ('+report.review.length+')',area);review.type='button';review.className='btn';
      review.onclick=()=>window.PDSOfficePanels('Needs review',panel=>{
        for (const [ref,reason,party,date] of report.review) element('p',[date,party,ref,reason].filter(Boolean).join(' · '),panel);
      });
    }
  }
  window.PDSFinancialReport = {render, summarize};
})();
