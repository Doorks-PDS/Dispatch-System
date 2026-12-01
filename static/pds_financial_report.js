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
    payments:'Payment register', receivables:'Receivables'};
  const labels = {
    sales:['Issued sales before tax','invoices'], tax:['Sales tax on issued invoices','invoices'],
    taxable:['Taxable invoice lines','invoices'], nontaxable:['Non-taxable invoice lines','invoices'],
    expenses:['Authorized receipt spending','receipts'], bills:['Supplier bills entered','bills'],
    incoming:['Payments received','payments'], outgoing:['Payments sent','payments'],
    ar:['Tracked customer balances','receivables'], ap:['Open supplier balances','bills']
  };
  function summarize(sources, inPeriod) {
    const totals = {}, entries = [], review = [];
    for (const [metric, [,source]] of Object.entries(labels)) totals[metric] = sources[source] ? 0 : null;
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
      else include('expenses', r.date, ref, r.vendor, r.amount, r.category || 'Uncategorized');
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
      rows.push([['ar','ap'].includes(key)?'Current balance total':'Period total',label,'','','','',val===null?'':(val/100).toFixed(2),val===null?sourceLabels[source]+' unavailable':'']);
    }
    for (const e of report.entries) rows.push([['ar','ap'].includes(e.metric)?'Current balance':'Period activity',labels[e.metric][0],e.date,e.reference,e.party,e.category,(e.amount/100).toFixed(2),'']);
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
  async function render(host, receipts, fetchJSON, inPeriod, period) {
    const endpoints = {invoices:'/accounting/reports/invoices', bills:'/accounting-ledger/pds/bills',
      payments:'/accounting-ledger/pds/payments', receivables:'/accounting/receivables'};
    const sources = {receipts}, missing = [];
    await Promise.all(Object.entries(endpoints).map(async ([key,url]) => {
      try {
        const data=await fetchJSON(url);
        const rows=key==='invoices'?data.invoices:data.items;
        if (!Array.isArray(rows)) throw Error('Invalid response');
        sources[key]=rows;
      } catch { missing.push(key); }
    }));
    if (!host.isConnected) return;
    const report=summarize(sources,inPeriod);
    const area=element('section',''); area.className='pds-financial-report';host.prepend(area);
    const head=element('div','',area);head.className='pds-report-heading';
    element('h3','Sales, tax & cash activity',head);
    const csv=element('button','Export report CSV',head);csv.className='btn pds-export';csv.type='button';
    csv.onclick=()=>download(report,period,missing);
    if(missing.length) element('p','Unavailable for this session: '+missing.map(k=>sourceLabels[k]).join(', ')+'.',area).setAttribute('role','status');
    const grid=element('div','',area);grid.className='pds-report-grid';
    function showMetrics(keys,parent) {
      for (const key of keys) {
        const details=element('details','',parent), summary=element('summary','',details);
        element('small',labels[key][0],summary);
        const val=report.totals[key];element('strong',val===null?'Unavailable':money(val),summary);
        const rows=report.entries.filter(e=>e.metric===key);
        if(!rows.length) element('p',val===null?'Source unavailable.':'No entries.',details);
        for(const row of rows) {
          const item=element('div','',details);item.className='pds-register-entry';
          const text=[row.date,row.party,row.reference,row.category].filter(Boolean).join(' · ');
          const label=element(['sales','tax','taxable','nontaxable'].includes(key)?'a':'span',text,item);
          if(label.tagName==='A'){label.href='/documents/download/'+encodeURIComponent(row.reference+'.pdf')+'?inline=1';label.target='_blank';label.rel='noopener';}
          element('strong',money(row.amount),item);
        }
      }
    }
    showMetrics(['sales','taxable','nontaxable','tax','expenses','bills','incoming','outgoing'],grid);
    element('p','Sales and tax use issued PDS invoices with a verified copy. Receipt spending uses authorized receipts. Supplier bills and payments are shown separately.',area).className='hint';
    element('h4','Outstanding balances today',area);
    const current=element('div','',area);current.className='pds-report-grid';showMetrics(['ar','ap'],current);
    if (report.review.length) {
      const panel=element('details','',area);element('summary','Needs review ('+report.review.length+')',panel);
      for (const [ref,reason,party,date] of report.review) element('p',[date,party,ref,reason].filter(Boolean).join(' · '),panel);
    }
  }
  window.PDSFinancialReport = {render, summarize};
})();
