// Show a separate accounting receipt. Rendering this never queues or retries anything.
window.pdsQuickBooksFeedback = function ({kind, number, current, review}) {
  const invoice = kind === 'invoice';
  if ((!invoice && kind !== 'supplier_po') || !current()) return null;
  const subject = invoice ? 'invoice' : 'PO';
  const notice = 'With QuickBooks Desktop connected, the first email to the '+(invoice?'customer':'supplier')+' also queues a fully matched '+subject+' for Web Connector.';
  const ordered = 'With QuickBooks Desktop connected, choosing “Ordered” queues the PO for Web Connector if all matches are verified.';
  function render(anchor, result, leave) {
    if (!current() || !number || !anchor?.isConnected) return false;
    const status = result?.quickbooks;
    if (status && (status.number !== number || status.kind !== kind)) return false;
    const labels = {
      queued: 'Queued for Web Connector',
      issued: 'Awaiting QuickBooks receipt',
      linked: 'Linked',
      needs_review: 'Needs review'
    };
    let state = status?.state;
    let message = status?.message;
    if (!status) {
      // A local accounting review is not proof that Desktop received the document.
      if (!['prepared','already_in_review','needs_review','linked'].includes(result?.accounting_review)) return false;
      state = 'needs_review';
      message = result.accounting_review === 'linked' ? 'Check the existing QuickBooks activity before retrying.' :
        'Saved in Doorks. Check the QuickBooks status before uploading.';
    }
    if (!Object.hasOwn(labels,state)) return false;
    const waiting = Array.isArray(status?.waiting_items) ? status.waiting_items.filter(Boolean) : [];
    if (state === 'queued') message = waiting.length ? 'Waiting for item confirmation · '+waiting.join(', ') :
      'Doorks will save the number when Desktop confirms it.';
    const unresolved = state === 'needs_review';
    const card = document.createElement('div');
    card.dataset.qbFeedback = state;
    card.setAttribute('aria-live','polite');
    card.style.cssText = 'display:grid;gap:5px;flex-basis:100%;padding:10px 12px;border-radius:10px;overflow-wrap:anywhere;font-size:13px;line-height:1.45;'+
      (unresolved?'background:#fff4e1;color:#7b370b':'background:#eaf5f0;color:#1b5341');
    const title = document.createElement('strong');
    title.textContent = 'QuickBooks · '+number+' · '+labels[state];
    card.append(title);
    if (message) {
      const detail = document.createElement('span');
      detail.textContent = String(message);
      card.append(detail);
    }
    if (unresolved) {
      const button = document.createElement('button');
      button.type='button';
      button.className='btn';
      button.textContent='Review '+number;
      button.style.justifySelf='start';
      button.onclick=()=>{
        if (!current() || !card.isConnected) return;
        leave?.();
        review(kind,number);
      };
      card.append(button);
    }
    anchor.after(card);
    card.scrollIntoView?.({block:'nearest'});
    return true;
  }
  function show(anchor, result, leave) {
    try { return render(anchor, result, leave); }
    catch (error) {
      // A failed status display must never suggest repeating an accepted email or save.
      console.warn('Unable to show the QuickBooks receipt',error);
      return false;
    }
  }
  return {notice, ordered, show};
};
