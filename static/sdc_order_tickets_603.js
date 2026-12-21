/* SDC order tickets. Ephemeral UI state only; all records use server stores. */
(() => {
  'use strict';
  let active = null;
  const labels = {estimate:'Estimate', invoice:'Invoice', purchase_order:'Purchase order', expense:'Expense', receipt:'Receipt', packing_slip:'Packing slip', vendor_bill:'Supplier bill', other:'Document'};
  const element = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = String(text);
    return node;
  };
  const button = (label, action, cls = 'btn') => {
    const node = element('button', cls, label); node.type = 'button'; node.onclick = action; return node;
  };
  const money = value => value === null || value === undefined || value === '' || !Number.isFinite(Number(value)) ? '' : Number(value).toLocaleString('en-US', {style:'currency', currency:'USD'});
  const reference = order => String(order.order_number || order.ref || order.job_number || order.work_order_number || order.id || '');
  const read = async (url, options = {}) => {
    const response = await fetch(url, {...options, credentials:'same-origin'});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Unable to complete the request.');
    return data;
  };

  async function open(orderId, options = {}) {
    if (!orderId) return;
    if (active && !active.close()) return;
    const originalFocus = document.activeElement;
    const oldOverflow = document.body.style.overflow;
    const backdrop = element('div', 'sdc603-backdrop');
    const dialog = element('section', 'sdc603-ticket');
    dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-label', 'SDC order ticket'); dialog.tabIndex = -1;
    const header = element('header', 'sdc603-head');
    const titleBox = element('div'); const title = element('h2', '', 'Order ticket');
    const subtitle = element('p', '', 'Saddleback Design Co.'); titleBox.append(title, subtitle);
    const closeButton = button('Close', () => close()); header.append(titleBox, closeButton);
    const content = element('div', 'sdc603-loading', 'Loading saved order and documents…');
    dialog.append(header, content); backdrop.append(dialog); document.body.append(backdrop);
    document.body.style.overflow = 'hidden'; dialog.focus();
    let context = null, dirty = false, busy = false, brief = null;
    const base = '/sdc/order-tickets/' + encodeURIComponent(String(orderId));
    const reopen = () => open(orderId, options);
    function close(navigating = false) {
      if (busy) return false;
      if (dirty && !window.confirm('Discard the unfinished document upload?')) return false;
      document.removeEventListener('keydown', onKey);
      backdrop.remove(); document.body.style.overflow = oldOverflow;
      if (active?.element === backdrop) active = null;
      if (originalFocus?.isConnected) originalFocus.focus();
      if (!navigating && options.onClose) options.onClose();
      return true;
    }
    function onKey(event) {
      if(document.querySelector('dialog:modal'))return;
      if (event.key === 'Escape') { event.preventDefault(); close(); return; }
      if (event.key !== 'Tab') return;
      const focusable = [...dialog.querySelectorAll('button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex="0"]')].filter(node => node.getClientRects().length);
      if (!focusable.length) { event.preventDefault(); dialog.focus(); return; }
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
    document.addEventListener('keydown', onKey);
    backdrop.onclick = event => { if (event.target === backdrop) close(); };
    active = {element:backdrop, close};
    function navigate(callback, ...args) {
      if (!callback || !close(true)) return;
      Promise.resolve(callback(...args, reopen)).catch(error => window.alert(error.message || 'Could not open the document.'));
    }
    function status(node, text, error = false) {
      node.textContent = text; node.classList.toggle('sdc603-error', error);
    }
    function field(form, label, type = 'text', placeholder = '') {
      const wrap = element('label', '', label); const input = element(type === 'textarea' ? 'textarea' : type === 'select' ? 'select' : 'input', 'input');
      if (input.tagName === 'INPUT') input.type = type;
      if (placeholder) input.placeholder = placeholder;
      wrap.append(input); form.append(wrap); return input;
    }
    function docCard(doc, destination, linking = false) {
      const card = element('div', 'sdc603-document');
      card.append(element('strong', '', (labels[doc.document_type] || 'Document') + (doc.number ? ' · ' + doc.number : '')));
      if (doc.title) card.append(element('p', '', doc.title));
      const meta = [doc.date ? doc.date.slice(0, 10) : '', doc.status, money(doc.amount)].filter(Boolean).join(' · ');
      if (meta) card.append(element('p', '', meta));
      if (linking) {
        const action = button('Link to this order', async () => {
          if (dirty && !window.confirm('Discard the unfinished upload before linking this saved document?')) return;
          if (!window.confirm('Link ' + (doc.number || doc.title || labels[doc.document_type] || 'this document') + ' to order ' + context.order_reference + '?')) return;
          action.disabled = true; busy = true; closeButton.disabled = true;
          try {
            await read(base + '/link', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({collection:doc.collection, record_id:doc.id})});
            dirty = false; await refresh();
          } catch (error) { status(linkMessage, error.message, true); action.disabled = false; }
          finally { busy = false; closeButton.disabled = false; }
        }); card.append(action);
      } else if (doc.file_url) {
        const link = element('a', 'sdc603-file', '↗ Open file'); link.href = doc.file_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; card.append(link);
      } else if (doc.collection !== 'document_vault' && options.onOpen) {
        card.append(button('Open ' + (labels[doc.document_type] || 'document').toLowerCase(), () => navigate(options.onOpen, doc, context.order)));
      }
      if (doc.collection === 'document_vault' && doc.notes) {
        const details = element('details'); details.append(element('summary', 'sdc603-muted', 'Saved notes'));
        const text = element('p', '', doc.notes); text.style.whiteSpace = 'pre-wrap'; details.append(text); card.append(details);
      }
      destination.append(card);
    }
    let linkMessage;
    async function refresh() {
      const next = await read(base);
      if (!backdrop.isConnected) return;
      context = next; brief = null; title.textContent = 'Order ' + next.order_reference;
      subtitle.textContent = next.order.customer || next.order.customer_name || 'Saddleback Design Co.';
      content.className = 'sdc603-layout'; content.replaceChildren();
      const main = element('div', 'sdc603-main'), aside = element('aside', 'sdc603-aside');
      aside.setAttribute('aria-label', 'Order documents and accounting'); content.append(main, aside);
      const overview = element('section', 'sdc603-card'); overview.append(element('h3', '', '📋 Order details'));
      overview.append(element('span', 'sdc603-pill', next.order.status || 'Status not recorded'));
      const meta = element('dl', 'sdc603-meta');
      for (const [key, label] of [['customer','Customer'],['customer_name','Customer'],['order_date','Order date'],['date','Date'],['channel','Sales channel'],['contact','Contact'],['address','Address'],['item','Item'],['description','Work / product details'],['notes','Order notes']]) {
        if (!next.order[key] || (key === 'customer_name' && next.order.customer) || (key === 'date' && next.order.order_date)) continue;
        const block = element('div', ['address','item','description','notes'].includes(key) ? 'sdc603-wide' : '');
        block.append(element('dt', '', label), element('dd', '', next.order[key])); meta.append(block);
      }
      overview.append(meta);
      if (options.onEdit) { const actions = element('div', 'sdc603-actions'); actions.append(button('Edit order', () => navigate(options.onEdit, next.order))); overview.append(actions); }
      main.append(overview);
      if(next.atlas_messages?.length && window.atlasInbox?.detail){
        const mail=element('details','sdc603-card');
        mail.append(element('summary','','Atlas Center emails ('+next.atlas_messages.length+')'));
        for(const item of next.atlas_messages){
          const link=button([item.received?.slice(0,10),item.subject||'Email'].filter(Boolean).join(' · '),()=>{
            if(close(true))window.atlasInbox.detail(item.id);
          });
          link.style.cssText='display:block;max-width:100%;white-space:normal;overflow-wrap:anywhere;text-align:left;margin-top:.5rem';
          mail.append(link);
        }
        main.append(mail);
      }

      const financial = element('section', 'sdc603-card'); financial.append(element('h3', '', '💳 Payment & cost review'));
      const values = element('dl', 'sdc603-meta');
      for (const [key, label] of [['payment_received','Payment received'],['sales_tax_collected','Sales tax collected'],['shipping_cost','Shipping cost'],['cost_of_goods','Cost of goods']]) {
        const block = element('div'); block.append(element('dt','',label),element('dd','',money(next.order[key]) || 'Not verified')); values.append(block);
      }
      financial.append(values, element('p','sdc603-muted','Use Edit order to enter verified payment and cost amounts. Uploaded receipts stay attached here; record their amounts in Expenses.'));
      main.append(financial);

      const moses = element('section', 'sdc603-card'); moses.append(element('h3', '', 'Atlas · Ticket review'));
      const mosesBody = element('div'); mosesBody.append(element('p','sdc603-muted','Review the saved order, linked documents and details still needed.'));
      const mosesActions = element('div','sdc603-actions');
      const review = button('Review this ticket', async () => {
        review.disabled = true;
        try {
          brief = await read(base + '/brief'); if (!backdrop.isConnected) return;
          mosesBody.replaceChildren();
          const counts = brief.document_counts || {};
          mosesBody.append(element('p','sdc603-muted',Object.entries(counts).map(([key,value])=>value+' '+(labels[key]||key).toLowerCase()+(value===1?'':'s')).join(' · ')));
          const list = element('ul','sdc603-brief-list'); for (const item of brief.review_items || []) list.append(element('li','',item));
          if (list.children.length) mosesBody.append(list); else mosesBody.append(element('p','sdc603-muted','The reviewed document links and payment fields are populated.'));
          mosesBody.append(element('p','sdc603-muted','Based on saved SDC records. Review the original documents before sending or recording payments.'));
          if (options.onMoses) { const chat = button('Ask Atlas about this order',()=>navigate(options.onMoses,next.order,brief)); mosesBody.append(chat); }
        } catch (error) { mosesBody.replaceChildren(element('p','sdc603-status sdc603-error',error.message)); }
        finally { review.disabled = false; }
      }); mosesActions.append(review); moses.append(mosesBody, mosesActions); main.append(moses);

      const docs = element('section','sdc603-card'); docs.append(element('h3','','📎 Documents & receipts'));
      if (options.onCreate) {
        const create = element('div','sdc603-action-grid');
        for (const [type,label] of [['estimate','＋ Estimate'],['invoice','＋ Invoice'],['purchase_order','＋ Purchase order'],['expense','＋ Expense']]) create.append(button(label,()=>navigate(options.onCreate,type,next.order)));
        docs.append(create);
      }
      const uploadToggle = button('↑ Upload receipt or document',()=>{uploadForm.hidden=!uploadForm.hidden;if(!uploadForm.hidden)type.focus();}); docs.append(uploadToggle);
      const uploadForm = element('form','sdc603-form'); uploadForm.hidden = true;
      const type = field(uploadForm,'Document type','select');
      for(const value of ['receipt','purchase_order','estimate','invoice','packing_slip','vendor_bill','other']){const option=element('option','',labels[value]||value);option.value=value;type.append(option);}
      const file = field(uploadForm,'File','file'); file.accept='.pdf,.png,.jpg,.jpeg,.webp,.doc,.docx,.xls,.xlsx,.csv,.txt,.rtf,.ppt,.pptx,.odt,.ods';
      const vendor = field(uploadForm,'Supplier / document source');
      const number = field(uploadForm,'Document number');
      const date = field(uploadForm,'Document date','date');
      const notes = field(uploadForm,'Notes','textarea');
      uploadForm.append(element('p','sdc603-muted','Up to 12 MB. Select a file or enter notes. The document will be linked to this order.'));
      const uploadSubmit=element('button','btn btn-orange','Save document');uploadSubmit.type='submit';
      const uploadStatus=element('p','sdc603-status');uploadStatus.setAttribute('role','status');uploadForm.append(uploadSubmit,uploadStatus);
      uploadForm.addEventListener('input',()=>dirty=true); uploadForm.addEventListener('change',()=>dirty=true);
      uploadForm.onsubmit=async event=>{
        event.preventDefault(); if(busy)return;
        const selected=file.files?.[0];
        if(!selected&&!notes.value.trim()){status(uploadStatus,'Choose a file or enter notes.',true);return;}
        if(selected&&(selected.size===0||selected.size>12*1024*1024)){status(uploadStatus,'Choose a file between 1 byte and 12 MB.',true);return;}
        const body=new FormData();body.append('document_type',type.value);body.append('vendor',vendor.value.trim());body.append('document_number',number.value.trim());body.append('document_date',date.value);body.append('notes',notes.value.trim());if(selected)body.append('file',selected);
        busy=true;uploadSubmit.disabled=true;closeButton.disabled=true;status(uploadStatus,'Saving document…');
        try{await read(base+'/documents',{method:'POST',body});dirty=false;await refresh();}
        catch(error){status(uploadStatus,error.message,true);uploadSubmit.disabled=false;}
        finally{busy=false;closeButton.disabled=false;}
      };docs.append(uploadForm);
      if(next.ambiguous_references)docs.append(element('p','sdc603-notice',next.ambiguous_references+' historical reference(s) use an order number shared by multiple orders. Use “Link a saved document” to choose the correct document.'));
      const groups=[['Estimates',['estimate']],['Invoices',['invoice']],['Purchase orders',['purchase_order']],['Receipts & expenses',['receipt','expense','vendor_bill']],['Other documents',['packing_slip','other']]];
      for(const [label,kinds] of groups){
        const rows=(next.documents||[]).filter(doc=>kinds.includes(doc.document_type));
        if(!rows.length)continue;
        const group=element('div','sdc603-group');const heading=element('h4','',label);heading.append(element('span','sdc603-count',rows.length));group.append(heading);
        for(const doc of rows)docCard(doc,group);docs.append(group);
      }
      if(!(next.documents||[]).length)docs.append(element('p','sdc603-muted','No documents linked yet. Create a document, upload a file, or link a saved record below.'));

      const linker=element('details','sdc603-linker');linker.append(element('summary','','Link a saved document'));
      const searchForm=element('form','sdc603-form');
      const collection=field(searchForm,'Saved records','select');
      for(const [value,label] of [['estimates_invoices','Estimates & invoices'],['purchase_orders','Purchase orders'],['expenses','Expenses'],['document_vault','Uploaded documents']]){const option=element('option','',label);option.value=value;collection.append(option);}
      const query=field(searchForm,'Search','search','Number, supplier or customer');query.maxLength=120;
      const find=element('button','btn','Find saved documents');find.type='submit';searchForm.append(find);
      linkMessage=element('p','sdc603-status');linkMessage.setAttribute('role','status');
      const results=element('div');searchForm.append(linkMessage,results);linker.append(searchForm);docs.append(linker);
      searchForm.onsubmit=async event=>{
        event.preventDefault();find.disabled=true;status(linkMessage,'Searching saved SDC documents…');results.replaceChildren();
        try{const found=await read(base+'/candidates?collection='+encodeURIComponent(collection.value)+'&q='+encodeURIComponent(query.value));if(!results.isConnected)return;status(linkMessage,found.matching_count?'Showing '+found.items.length+' of '+found.matching_count+' matching records.':'No unlinked matching documents.');for(const item of found.items||[])docCard(item,results,true);}
        catch(error){status(linkMessage,error.message,true);}finally{find.disabled=false;}
      };aside.append(docs);
    }
    try { await refresh(); } catch(error) { content.className='sdc603-loading sdc603-error';content.textContent=error.message; }
    return {close,refresh};
  }
  window.SdcOrderTickets = {open};
})();
