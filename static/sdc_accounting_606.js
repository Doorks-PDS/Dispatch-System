(() => {
  'use strict';
  let savedFilters = null; // Period choices only; financial records stay in this view.
  const money = value => {
    if (value === null || value === undefined || value === '') return '—';
    const match = String(value).trim().match(/^(-?)(\d+)(?:\.(\d{1,2}))?$/);
    if (!match) return '—';
    const whole = match[2].replace(/^0+(?=\d)/, '').replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return (match[1] ? '-$' : '$') + whole + '.' + (match[3] || '').padEnd(2, '0');
  };
  const issueText = issue => typeof issue === 'string' ? issue : String(issue?.message || issue?.code || 'Source details need review');
  const element = (tag, text = '', className = '') => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  };

  async function render(options) {
    const {host, fetchJSON, isActive = () => true} = options;
    if (!host || !isActive()) return;
    const now = new Date(), today = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
    const state = {period:'month', month:today.slice(0, 7), year:today.slice(0, 4), from_date:'', to_date:'', ...savedFilters, ...options.filters};
    if (!['month', 'year', 'all', 'custom'].includes(state.period)) state.period = 'month';
    host.innerHTML = `<div class="sdc-accounting" id="sdcAccounting606">
      <section class="card">
        <div class="sdc-accounting-head"><div><div class="sdc-accounting-kicker">Saddleback Design Co.</div><h2>Accounting Hub</h2><p class="hint">Sales, payments, expenses, and balances in one place.</p></div><div class="sdc-accounting-actions"><button type="button" class="btn" id="sdcAccountBack">← Dashboard</button><button type="button" class="btn btn-orange" id="sdcAccountNewExpense">+ Add expense</button></div></div>
        <nav class="sdc-accounting-nav" aria-label="Accounting sections"><button type="button" data-account-section="overview">Overview</button><button type="button" data-account-section="orders">Sales & orders</button><button type="button" data-account-section="payments">Income & payments</button><button type="button" data-account-action="expenses">Expenses</button><button type="button" data-account-action="documents">Receipts & statements</button><button type="button" data-account-section="reports">Reports & exports</button></nav>
        <div class="sdc-accounting-filters" id="sdcAccountOverview"><div class="sdc-accounting-periods" role="group" aria-label="Accounting period"><button type="button" data-account-period="month">Month</button><button type="button" data-account-period="year">Year</button><button type="button" data-account-period="all">All time</button><button type="button" data-account-period="custom">Date range</button></div><label class="sdc-accounting-field" id="sdcAccountMonthField">Month<input class="input" type="month" id="sdcAccountMonth"></label><label class="sdc-accounting-field" id="sdcAccountYearField" hidden>Year<input class="input" type="number" min="1900" max="9999" step="1" id="sdcAccountYear"></label><label class="sdc-accounting-field" id="sdcAccountFromField" hidden>From<input class="input" type="date" id="sdcAccountFrom"></label><label class="sdc-accounting-field" id="sdcAccountToField" hidden>Through<input class="input" type="date" id="sdcAccountTo"></label><button type="button" class="btn" id="sdcAccountRefresh">Refresh</button></div>
        <p class="sdc-accounting-status" id="sdcAccountStatus" role="status" aria-live="polite">Loading saved accounting records…</p>
        <div class="sdc-accounting-metrics" id="sdcAccountMetrics" aria-live="polite"></div>
        <div class="sdc-accounting-cashflow" id="sdcAccountCashFlow" hidden></div>
        <details class="sdc-accounting-review" id="sdcAccountReview" hidden><summary id="sdcAccountReviewSummary">Details to review</summary><div id="sdcAccountReviewBody"></div></details>
        <p class="sdc-accounting-history" id="sdcAccountHistory" hidden></p>
      </section>
      <div class="sdc-accounting-columns"><section class="card"><div class="sdc-accounting-section-head"><div><h3>Sales by category</h3><p class="hint">Order sales less recorded refunds.</p></div></div><div class="sdc-accounting-groups" id="sdcAccountSalesCategories"></div></section><section class="card"><div class="sdc-accounting-section-head"><div><h3>Expenses by category</h3><p class="hint">All expense types. Open Expenses to review business, personal, and unclassified spending.</p></div><button type="button" class="btn" data-account-action="expenses">Open expenses</button></div><div class="sdc-accounting-groups" data-kind="expense" id="sdcAccountExpenseCategories"></div></section></div>
      <section class="card" id="sdcAccountOrders"><div class="sdc-accounting-section-head"><div><h3>Sales & orders</h3><p class="hint" id="sdcAccountOrderHint">Saved orders in the selected period.</p></div><button type="button" class="btn" id="sdcAccountAllOrders">Orders & production</button></div><div class="sdc-accounting-scroll" id="sdcAccountOrderRows"></div><button type="button" class="btn" id="sdcAccountMoreOrders" hidden style="margin-top:12px">Show all orders</button></section>
      <section class="card" id="sdcAccountPayments"><div class="sdc-accounting-section-head"><div><h3>Income & payment activity</h3><p class="hint">Dated payment records, with their source and review status.</p></div><div class="sdc-accounting-actions"><button type="button" class="btn" id="sdcAccountReceived">Payments received</button><button type="button" class="btn" id="sdcAccountSent">Payments sent</button></div></div><div class="sdc-accounting-scroll" id="sdcAccountPaymentRows"></div><button type="button" class="btn" id="sdcAccountMorePayments" hidden style="margin-top:12px">Show all payments</button></section>
      <section class="card"><h3>Accounts & records</h3><p class="hint" style="margin-bottom:0">Open the existing records and workflows.</p><div class="sdc-accounting-tool-grid" id="sdcAccountTools"></div></section>
      <section class="card" id="sdcAccountReports"><div class="sdc-accounting-section-head"><div><h3>Reports & exports</h3><p class="hint">Export this selection or open the detailed order and tax report.</p></div></div><div class="sdc-accounting-actions" style="margin-top:16px"><button type="button" class="btn" id="sdcAccountExportSummary" disabled>Summary CSV</button><button type="button" class="btn" id="sdcAccountExportOrders" disabled>Orders CSV</button><button type="button" class="btn" id="sdcAccountExportPayments" disabled>Payments CSV</button><button type="button" class="btn" id="sdcAccountExportExpenses" disabled>Expenses CSV</button><button type="button" class="btn" id="sdcAccountExportCategories" disabled>Category totals CSV</button><button type="button" class="btn" id="sdcAccountExportHistory" disabled>Undated payment history CSV</button><button type="button" class="btn" id="sdcAccountTaxReport">Order sales & tax details</button></div><details class="sdc-accounting-basis"><summary>How these figures are counted</summary><ul id="sdcAccountBasis"><li>Sales follow order dates. Money received follows explicit payment dates.</li><li>Recorded cash flow is based on saved source records and is not a reconciled bank balance.</li></ul></details></section>
    </div>`;
    const shell = host.querySelector('#sdcAccounting606'), q = id => shell.querySelector('#' + id);
    const nav=shell.querySelector('.sdc-accounting-nav');
    window.PDSOperations?.apply(nav,'Accounting Hub','sdc',[...nav.children].map(n=>({label:n.textContent})));
    if(options.editLayout){
      const edit=element('button','▦ Platform Editor','btn');edit.type='button';edit.onclick=options.editLayout;
      const settings=element('details','','sdc-accounting-review');
      settings.append(element('summary','Accounting settings'),edit);
      q('sdcAccountTools').after(settings);
      if(options.findSettings){options.findSettings(edit);edit.remove()}
    }
    const alive = () => shell.isConnected && isActive();
    let data = null, serial = 0, allOrders = false, allPayments = false;
    const go = (name, argument) => {if (alive() && typeof options[name] === 'function') return options[name](argument);};
    const expenseFilters = () => ({...state, person:'all', scope:'all'});
    q('sdcAccountBack').onclick = () => go('onBack');
    q('sdcAccountNewExpense').onclick = () => go('onNewExpense', expenseFilters());
    q('sdcAccountAllOrders').onclick = () => go('onOrders');
    q('sdcAccountReceived').onclick = () => go('onReceived');
    q('sdcAccountSent').onclick = () => go('onSent');
    q('sdcAccountTaxReport').onclick = () => go('onSalesReport');
    for (const button of shell.querySelectorAll('[data-account-action]')) button.onclick = () => button.dataset.accountAction === 'expenses' ? go('onExpenses', expenseFilters()) : go('onDocuments');
    const sections = {overview:'sdcAccountOverview', orders:'sdcAccountOrders', payments:'sdcAccountPayments', reports:'sdcAccountReports'};
    for (const button of shell.querySelectorAll('[data-account-section]')) button.onclick = () => q(sections[button.dataset.accountSection]).scrollIntoView({behavior:'smooth', block:'start'});
    for (const [title, note, action] of [
      ['Atlas Center', 'Review forwarded bills, receipts and original attachments.', 'onAtlasInbox'],
      ['Accounts receivable', 'Review customer balances and payment records.', 'onReceivables'],
      ['Accounts payable', 'Review purchase order commitments and payment status.', 'onPayables'],
      ['Supplier bills & payments', 'Open saved supplier bills and manually recorded payments.', 'onBills'],
      ['Receipts & statements', 'Open supporting files and link them to the right expense.', 'onDocuments'],
      ['Inventory & receiving', 'Review purchase orders and received stock.', 'onInventory'],
      ['Suppliers', 'Open the supplier directory and account details.', 'onSuppliers']
    ]) {
      const button = element('button', '', 'sdc-accounting-tool');
      button.type = 'button';button.append(element('strong', title), element('span', note));button.onclick = () => go(action);q('sdcAccountTools').append(button);
    }
    for (const [id, key] of [['sdcAccountMonth','month'], ['sdcAccountYear','year'], ['sdcAccountFrom','from_date'], ['sdcAccountTo','to_date']]) {
      q(id).value = state[key];q(id).onchange = () => {state[key] = q(id).value;load();};
    }
    function controls() {
      for (const button of shell.querySelectorAll('[data-account-period]')) button.setAttribute('aria-pressed', String(button.dataset.accountPeriod === state.period));
      q('sdcAccountMonthField').hidden = state.period !== 'month';q('sdcAccountYearField').hidden = state.period !== 'year';
      q('sdcAccountFromField').hidden = q('sdcAccountToField').hidden = state.period !== 'custom';
    }
    for (const button of shell.querySelectorAll('[data-account-period]')) button.onclick = () => {state.period = button.dataset.accountPeriod;load();};
    q('sdcAccountRefresh').onclick = load;
    function clear() {
      data = null;
      for (const id of ['sdcAccountMetrics','sdcAccountSalesCategories','sdcAccountExpenseCategories','sdcAccountOrderRows','sdcAccountPaymentRows','sdcAccountReviewBody']) q(id).replaceChildren();
      for (const id of ['sdcAccountCashFlow','sdcAccountReview','sdcAccountHistory','sdcAccountMoreOrders','sdcAccountMorePayments']) q(id).hidden = true;
      for (const id of ['sdcAccountExportSummary','sdcAccountExportOrders','sdcAccountExportPayments','sdcAccountExportExpenses','sdcAccountExportCategories','sdcAccountExportHistory']) q(id).disabled = true;
    }
    function groups(id, rows) {
      const box = q(id);box.replaceChildren();
      if (!rows?.length) {box.append(element('div', 'No categorized records for this period.', 'sdc-accounting-empty'));return;}
      const magnitude = value => Number.isFinite(Number(value)) ? Math.abs(Number(value)) : 0;
      const max = Math.max(1, ...rows.map(row => magnitude(row.net)));
      for (const row of rows) {
        const group = element('div', '', 'sdc-accounting-group'), name = element('strong', row.name || 'Uncategorized');
        name.append(element('small', String(row.count || 0) + ' records' + (row.review_count ? ' · ' + row.review_count + ' need review' : '')));
        group.append(name, element('strong', money(row.net), 'sdc-accounting-amount'));
        const bar = element('div', '', 'sdc-accounting-bar'), fill = element('span');
        fill.style.width = Math.min(100, magnitude(row.net) / max * 100) + '%';bar.append(fill);group.append(bar);box.append(group);
      }
    }
    function table(id, headings) {
      const box = q(id);box.replaceChildren();const node = element('table', '', 'sdc-accounting-table'), head = element('thead'), row = element('tr');
      for (const name of headings) {const th = element('th', name);th.scope = 'col';row.append(th);}
      head.append(row);node.append(head);const body = element('tbody');node.append(body);box.append(node);return body;
    }
    function reviewTag(cell, row, includedKey) {
      if (row[includedKey] === false) cell.append(element('span', 'Excluded from this total', 'sdc-accounting-tag review'));
      else if (row.issues?.length) cell.append(element('span', 'Details to review', 'sdc-accounting-tag review'));
      if (row.exclusion_reason) cell.append(element('small', String(row.exclusion_reason).replaceAll('_', ' ')));
      if (row.issues?.length) cell.title = row.issues.map(issueText).join(' · ');
    }
    function drawOrders() {
      const rows = data.orders || [];q('sdcAccountOrderHint').textContent = rows.length + ' saved order records · ' + String(data.summary?.included_order_count || 0) + ' included in sales.';
      if (!rows.length) {q('sdcAccountOrderRows').replaceChildren(element('div', 'No order records for this period.', 'sdc-accounting-empty'));return;}
      const body = table('sdcAccountOrderRows', ['Order date','Order / customer','Category / channel','Net order sales']);
      for (const row of (allOrders ? rows : rows.slice(0, 6))) {
        const tr = element('tr'), date = element('td', row.date || 'Missing date'), name = element('td'), category = element('td', row.category || 'Uncategorized'), amount = element('td', money(row.net_sales));
        if (row.record_id && row.source === 'workspace' && typeof options.onOpenOrder === 'function') {
          const open = element('button', row.order_number || 'Open order', 'btn');open.type = 'button';open.onclick = () => go('onOpenOrder', row.record_id);name.append(open);
        } else name.append(element('strong', row.order_number || 'Historical order'));
        name.append(element('small', row.customer || 'Customer not recorded'));category.append(element('small', row.channel || 'Channel not recorded'));
        date.append(element('small', row.source === 'workspace' ? 'Saved order' : 'Historical source'));reviewTag(amount, row, 'included_in_sales');
        tr.append(date, name, category, amount);body.append(tr);
      }
      q('sdcAccountMoreOrders').hidden = rows.length <= 6;q('sdcAccountMoreOrders').textContent = allOrders ? 'Show fewer orders' : 'Show all ' + rows.length + ' orders';
    }
    function drawPayments() {
      const rows = data.payments || [];
      if (!rows.length) {q('sdcAccountPaymentRows').replaceChildren(element('div', 'No dated payment records for this period. Historical paid-order summaries appear separately above when available.', 'sdc-accounting-empty'));return;}
      const body = table('sdcAccountPaymentRows', ['Payment date','Party / reference','Direction / source','Amount']);
      for (const row of (allPayments ? rows : rows.slice(0, 6))) {
        const tr = element('tr'), date = element('td', row.date || 'Missing date'), party = element('td'), direction = element('td'), amount = element('td', money(row.amount));
        party.append(element('strong', row.party || 'Party not recorded'), element('small', row.reference_id || row.source_order_id || 'No reference recorded'));
        direction.append(element('strong', row.direction === 'received' ? 'Money received' : row.direction === 'sent' ? 'Money sent' : String(row.direction || row.kind || 'Payment').replaceAll('_', ' ')), element('small', [row.source, row.method].filter(Boolean).join(' · ').replaceAll('_', ' ')));
        if (row.verification) date.append(element('small', String(row.verification).replaceAll('_', ' ')));
        reviewTag(amount, row, 'included_in_cash_flow');tr.append(date, party, direction, amount);body.append(tr);
      }
      q('sdcAccountMorePayments').hidden = rows.length <= 6;q('sdcAccountMorePayments').textContent = allPayments ? 'Show fewer payments' : 'Show all ' + rows.length + ' payments';
    }
    q('sdcAccountMoreOrders').onclick = () => {allOrders = !allOrders;if (data) drawOrders();};
    q('sdcAccountMorePayments').onclick = () => {allPayments = !allPayments;if (data) drawPayments();};
    function draw() {
      const summary = data.summary || {}, count = key => Number(summary[key] || 0);
      q('sdcAccountMetrics').replaceChildren();
      for (const [title, key, note, action] of [
        ['Sales from orders','net_order_sales','Order totals less refunds · Order dates', () => q('sdcAccountOrders').scrollIntoView({behavior:'smooth'})],
        ['Recorded money received','recorded_receipts','Explicit payment dates · Before customer refunds', () => q('sdcAccountPayments').scrollIntoView({behavior:'smooth'})],
        ['Net expenses','net_expenses','All uses, less refunds · Includes '+money(summary.other_uncategorized_expenses)+' in Other / Uncategorized', () => go('onExpenses', expenseFilters())],
        ['Order sales less business expenses','order_sales_less_business_expenses',
          'Business expenses '+money(summary.business_expenses)+' · Personal '+money(summary.personal_expenses)+' · Unclassified '+money(summary.unclassified_expenses),
          () => go('onExpenses',{...expenseFilters(),scope:'business'})],
        ['Outstanding balance','outstanding_balance','Current balances on selected orders/documents', () => go('onReceivables')]
      ]) {
        const card = element('button', '', 'sdc-accounting-metric');card.type = 'button';card.dataset.metric = key;card.append(element('span', title), element('strong', money(summary[key])), element('small', note));card.onclick = action;q('sdcAccountMetrics').append(card);
      }
      const flow = q('sdcAccountCashFlow');flow.replaceChildren();flow.hidden = false;
      const caption = element('div', 'Recorded net cash flow');caption.append(element('small', 'Dated receipts + expense refunds − recorded cash outflows. Based on saved records.', 'hint'));
      flow.append(caption, element('strong', money(summary.net_recorded_cash_flow)));
      const issues = data.issues || [], partial = !!summary.partial || count('review_count') > 0 || issues.length > 0;
      q('sdcAccountReview').hidden = !partial;q('sdcAccountReviewSummary').textContent = count('review_count') ? count('review_count') + ' records need review' : 'Some source details need review';
      const review = q('sdcAccountReviewBody');review.replaceChildren();review.append(element('p', 'The figures include usable records. Missing dates, invalid amounts, conflicting copies, and uncertain payment links are flagged for review.'));
      if (issues.length) {const list = element('ul');for (const issue of issues) list.append(element('li', issueText(issue)));review.append(list);}
      const history = q('sdcAccountHistory');history.hidden = !count('undated_paid_summary_count');
      const historicalRows = data.undated_paid_summaries || [];
      const unknownHistoryAmounts = historicalRows.filter(row => row.amount === null || row.amount === undefined || row.amount === '').length;
      const unusableHistoryAmounts = historicalRows.filter(row => row.included_in_undated_summary === false || row.amount === null || row.amount === undefined || row.amount === '' || row.issue_codes?.some(code => ['conflict','invalid_amount'].includes(code))).length;
      const historyAmount = historicalRows.length && unknownHistoryAmounts === historicalRows.length ? 'No numeric paid amount is recorded for these summaries.' : historicalRows.length && unusableHistoryAmounts === historicalRows.length ? 'These amounts need review; no usable historical paid total is available.' : 'Known historical paid amounts: ' + money(summary.undated_paid_summary) + '.';
      history.textContent = count('undated_paid_summary_count') + ' historical paid-order summaries have no payment dates. ' + historyAmount + (unusableHistoryAmounts && unusableHistoryAmounts < historicalRows.length ? ' ' + unusableHistoryAmounts + ' summaries are excluded because their amounts need review.' : '') + ' These are shown separately and are not counted as dated money received.';
      groups('sdcAccountSalesCategories', data.breakdowns?.sales_by_category);groups('sdcAccountExpenseCategories', data.breakdowns?.expenses_by_category);
      drawOrders();drawPayments();
      const basis = q('sdcAccountBasis');basis.replaceChildren();
      for (const note of data.basis?.length ? data.basis : ['Sales follow order dates. Money received follows explicit payment dates.', 'Recorded cash flow is based on saved source records and is not a reconciled bank balance.']) basis.append(element('li', issueText(note)));
      q('sdcAccountStatus').textContent = count('order_count') + ' order records · ' + (data.payments || []).length + ' payment records · ' + (data.expenses || []).length + ' expense records for this selection.';
      for (const id of ['sdcAccountExportSummary','sdcAccountExportOrders','sdcAccountExportPayments','sdcAccountExportExpenses','sdcAccountExportCategories','sdcAccountExportHistory']) q(id).disabled = false;
    }
    function download(name, rows, period = state.period) {
      if (!data || !alive()) return;
      const cell = value => {let raw = String(value ?? '');if (!/^-?(?:\d+(?:\.\d+)?|\.\d+)$/.test(raw) && /^[\s]*[=+@-]/.test(raw)) raw = "'" + raw;return '"' + raw.replaceAll('"', '""') + '"';};
      const url = URL.createObjectURL(new Blob(['\ufeff' + rows.map(row => row.map(cell).join(',')).join('\r\n')], {type:'text/csv;charset=utf-8'}));
      const link = element('a');link.href = url;link.download = 'sdc_accounting_' + name + '_' + period + '.csv';document.body.append(link);link.click();link.remove();setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    q('sdcAccountExportSummary').onclick = () => {if (!data) return;download('summary', [['Metric','Value'], ['Period',state.period], ['Month',state.period === 'month' ? state.month : ''], ['Year',state.period === 'year' ? state.year : ''], ['From',state.period === 'custom' ? state.from_date : ''], ['Through',state.period === 'custom' ? state.to_date : ''], ...Object.entries(data.summary || {}), ['Basis',(data.basis || []).map(issueText).join(' | ')]]);};
    q('sdcAccountExportOrders').onclick = () => {if (!data) return;download('orders', [['Order date','Order','Customer','Category','Channel','Gross sales','Refunds','Net sales','Included in sales','Source','Record ID','Source collection','Source record ID','Legacy key','Review'], ...(data.orders || []).map(row => [row.date,row.order_number,row.customer,row.category,row.channel,row.total,row.refund_amount,row.net_sales,row.included_in_sales,row.source,row.record_id,row.source_collection,row.source_record_id,row.legacy_key,(row.issues || []).map(issueText).join(' | ')])]);};
    q('sdcAccountExportPayments').onclick = () => {if (!data) return;download('payments', [['Payment date','Party','Direction','Amount','Method','Reference','Source','Source record ID','Source order ID','Verification','Included in cash flow','Exclusion reason','Review'], ...(data.payments || []).map(row => [row.date,row.party,row.direction,row.amount,row.method,row.reference_id,row.source,row.source_record_id,row.source_order_id,row.verification,row.included_in_cash_flow,row.exclusion_reason,(row.issues || []).map(issueText).join(' | ')])]);};
    q('sdcAccountExportExpenses').onclick = () => {if (!data) return;download('expenses', [['Expense date','Original date','Vendor','Category','Description','Amount (+ expense / - refund)','Paid by','Person ID','Expense type','Payment method','Reference','Included in expenses','Included in cash flow','Source','Record ID','Source collection','Source record ID','Legacy key','Order ID','Supporting document links','Exclusion reason','Review'], ...(data.expenses || []).map(row => [row.date,row.original_date,row.vendor,row.category,row.description,row.amount,row.person_name,row.person_id,row.expense_scope,row.payment_method,row.reference,row.included_in_expenses,row.included_in_cash_flow,row.source,row.record_id,row.source_collection,row.source_record_id,row.legacy_key,row.source_order_id,(row.document_links || []).map(link => [link.document_id,link.document_line_id].filter(Boolean).join(':')).join(' | '),row.exclusion_reason,(row.issues || []).map(issueText).join(' | ')])]);};
    q('sdcAccountExportCategories').onclick = () => {if (!data) return;const rows = [['Breakdown','Category / channel','Gross sales','Expense outflows','Refunds','Net','Records','Records needing review']];for (const [key,label] of [['sales_by_category','Sales category'],['sales_by_channel','Sales channel'],['expenses_by_category','Expense category']]) for (const row of data.breakdowns?.[key] || []) rows.push([label,row.name,row.gross,row.outflows,row.refunds,row.net,row.count,row.review_count]);download('category_totals',rows);};
    q('sdcAccountExportHistory').onclick = () => {if (!data) return;download('undated_payment_history', [['Scope','Party','Amount','Reference','Source','Source record ID','Source order ID','Verification','Included in historical paid subtotal','Review'], ...(data.undated_paid_summaries || []).map(row => [row.scope || 'all_time_history',row.party,row.amount,row.reference_id,row.source,row.source_record_id,row.source_order_id,row.verification,row.included_in_undated_summary,(row.issues || []).map(issueText).join(' | ')])], 'all_history');};
    async function load() {
      savedFilters = {...state};controls();const request = ++serial;clear();
      const status = q('sdcAccountStatus');status.dataset.state = '';
      if (state.period === 'month' && !/^\d{4}-(0[1-9]|1[0-2])$/.test(state.month)) {status.textContent = 'Choose a month.';return;}
      if (state.period === 'year' && !/^\d{4}$/.test(state.year)) {status.textContent = 'Enter a four-digit year.';return;}
      if (state.period === 'custom' && (!state.from_date || !state.to_date || state.from_date > state.to_date)) {status.textContent = 'Choose a start and end date, with the start on or before the end.';return;}
      const params = new URLSearchParams({period:state.period});
      if (state.period === 'month') params.set('month',state.month);
      if (state.period === 'year') params.set('year',state.year);
      if (state.period === 'custom') {params.set('from_date',state.from_date);params.set('to_date',state.to_date);}
      status.textContent = 'Updating saved accounting records…';
      try {
        const result = await fetchJSON('/sdc/accounting/overview?' + params);
        if (!alive() || request !== serial) return;
        if (result.workspace !== 'sdc' || result.currency !== 'USD' || !result.summary) throw Error('The SDC accounting response is incomplete');
        data = result;allOrders = false;allPayments = false;draw();
      } catch (error) {
        if (!alive() || request !== serial) return;
        clear();status.dataset.state = 'error';status.textContent = 'Unable to load accounting: ' + (error.message || error) + '. Use Refresh to retry.';
      }
    }
    await load();
  }
  function renderDashboard({host,fetchJSON,openAccounting,today}) {
    const section=document.createElement('section');
    section.className='sdc-dashboard-finances';
    section.innerHTML=`<h3>Sales and spending</h3><div class="sdc-accounting-filters">
      <div class="sdc-accounting-periods" role="group" aria-label="Dashboard period"></div>
      <label hidden>Month<input class="input" type="month" name="month"></label>
      <label hidden>Year<input class="input" type="number" min="1900" max="9999" name="year"></label>
      <label hidden>From<input class="input" type="date" name="from_date"></label>
      <label hidden>Through<input class="input" type="date" name="to_date"></label></div>
      <div class="sdc-dashboard-amounts"></div><p class="hint" role="status"></p>`;
    host.append(section);
    const periods=section.querySelector('[role=group]'),metrics=section.querySelector('.sdc-dashboard-amounts');
    const status=section.querySelector('[role=status]'),fields=Array.from(section.querySelectorAll('input'));
    const defaults={month:today.slice(0,7),year:today.slice(0,4),from_date:today.slice(0,7)+'-01',to_date:today};
    let period='all',sequence=0;
    for(const [key,label] of [['month','Month'],['year','Year'],['all','All time'],['custom','Date range']]){
      const b=document.createElement('button');b.textContent=label;b.type='button';b.dataset.period=key;
      b.onclick=()=>{period=key;load();};periods.append(b);
    }
    for(const input of fields){input.value=defaults[input.name];input.onchange=load;}
    async function load(){
      const current=++sequence,filters={period};
      for(const b of periods.children)b.setAttribute('aria-pressed',String(b.dataset.period===period));
      for(const f of fields){
        const used=period===f.name || period==='custom' && ['from_date','to_date'].includes(f.name);
        f.parentElement.hidden=!used;if(used)filters[f.name]=f.value;
      }
      metrics.replaceChildren();status.textContent='Loading accounting totals…';
      if(Object.values(filters).includes('') || period==='custom' && filters.from_date>filters.to_date ||
          period==='year' && !/^[1-9]\d{3}$/.test(filters.year)){
        status.textContent='Choose a valid reporting period.';return;
      }
      try{
        const {summary}=await fetchJSON('/sdc/accounting/overview?'+new URLSearchParams(filters));
        if(!section.isConnected || current!==sequence)return;
        for(const [label,key] of [['Net order sales','net_order_sales'],['Recorded expenses','net_expenses'],['Net customer payments','net_recorded_receipts']]){
          const card=document.createElement('button'),amount=document.createElement('strong');
          card.className='btn';card.type='button';card.append(label,amount);metrics.append(card);
          amount.textContent=summary[key]==null?'Needs review':Number(summary[key]).toLocaleString('en-US',{style:'currency',currency:'USD'});
          card.onclick=()=>openAccounting({filters});
        }
        const usd=key=>Number(summary[key]||0).toLocaleString('en-US',{style:'currency',currency:'USD'});
        status.textContent='Business '+usd('business_expenses')+' · Personal '+usd('personal_expenses')+' · Unclassified '+usd('unclassified_expenses')+
          (summary.partial?' · Some records need review.':' · Net of refunds.');
      }catch(error){
        if(!section.isConnected || current!==sequence)return;
        status.textContent='Accounting totals unavailable. ';
        const retry=document.createElement('button');retry.type='button';retry.className='btn';retry.textContent='Retry';retry.onclick=load;status.append(retry);
      }
    }
    load();
  }

  window.SdcAccounting606 = {render,renderDashboard};
})();
