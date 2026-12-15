(() => {
  'use strict';
  const active = () => document.body.dataset.platform === 'sdc' || document.body.hasAttribute('data-sdc-page');
  const node = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  function panel(label) {
    const previous = document.activeElement;
    const dialog = node('dialog', '', 'sdc-record-drawer');
    dialog.setAttribute('aria-label', label);
    const bar = node('header');
    const close = node('button','Close','btn');
    close.type = 'button';
    close.onclick = () => dialog.close();
    bar.append(node('h2', label),close);
    dialog.append(bar);
    document.body.append(dialog);
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (previous?.isConnected && !document.querySelector('dialog:modal')) previous.focus();
    }, {once:true});
    dialog.showModal();
    return dialog;
  }
  function choose(select) {
    const label = select.getAttribute('aria-label') || select.labels?.[0]?.firstChild?.textContent?.trim() || select.name?.replaceAll('_',' ') || 'Choose an option';
    const dialog = panel(label);
    const options = Array.from(select.options);
    const filter = node('input');
    filter.type = 'search'; filter.placeholder = 'Search'; filter.setAttribute('aria-label','Search options');
    const group = node('div','','sdc-drawer-links');
    const draw = () => {
      group.replaceChildren();
      for (const option of options) {
        if (option.hidden || option.disabled || option.parentElement?.disabled || !option.label.toLowerCase().includes(filter.value.toLowerCase())) continue;
        const button = node('button',option.label || 'Clear selection','btn');
        button.type='button';
        button.setAttribute('aria-pressed',String(option.selected));
        button.onclick=() => {
          if (active() && select.isConnected && !select.disabled && option.isConnected && !option.disabled && select.selectedIndex!==option.index) {
            select.selectedIndex=option.index;
            select.dispatchEvent(new Event('input',{bubbles:true}));
            select.dispatchEvent(new Event('change',{bubbles:true}));
          }
          dialog.close();
        };
        group.append(button);
      }
      if (!group.childElementCount) group.append(node('p','No matching options.'));
    };
    if (options.length>8) {dialog.append(filter);filter.oninput=draw;}
    dialog.append(group);draw();
    (options.length>8 ? filter : group.querySelector('[aria-pressed=true]') || group.querySelector('button'))?.focus();
  }
  function openChoice(e) {
    const select = e.target.closest?.('select');
    if (!select || !active() || select.disabled || select.multiple || select.size>1) return;
    if (select.matches('#platformSelect, #sdcSpendPerson, #sdcSpendScope, .sdc-expense-form [name="person_id"], .sdc-expense-form [name="expense_scope"]')) return;
    if (e.type==='pointerdown' && e.button!==0) return;
    if (e.type==='keydown' && !['Enter',' ','ArrowDown','ArrowUp'].includes(e.key)) return;
    e.preventDefault();
    choose(select);
  }
  document.addEventListener('pointerdown',openChoice,true);
  document.addEventListener('keydown',openChoice,true);
  // Screen readers can invoke a click without sending a pointer event.
  document.addEventListener('click',e=>{if(e.detail===0)openChoice(e);},true);
  window.SdcRecordDrawer = async ({kind,item,fields,edit,load,openRelated}) => {
    if (!active()) return;
    const dialog = panel(String(item.name||item.customer||item.company||item.vendor||item.item||item.part_number||item.invoice_number||'Record'));
    const editButton=node('button','Edit','btn');
    editButton.onclick=()=>{dialog.close();edit();};
    dialog.querySelector('header').append(editButton);
    const values=node('dl');
    for (const field of fields) {
      if (item[field] == null || item[field]==='') continue;
      values.append(node('dt',field.replaceAll('_',' ')),node('dd',String(item[field])));
    }
    dialog.append(values);
    if (!['customers','vendors','products'].includes(kind)) return;
    const group=node('div','','sdc-drawer-links');dialog.append(node('h3','Related records'),group);
    group.textContent='Loading…';
    try {
      const result=await load();
      if (!dialog.open || !active()) return;
      group.replaceChildren();
      const names={orders:'Order',purchase_orders:'PO',estimates_invoices:'Document',expenses:'Expense',receivables:'Receivable',inventory:'Inventory'};
      for (const row of result.items) {
        const button=node('button',[row.type||names[row.collection],row.label,row.status].filter(Boolean).join(' · '),'btn');
        button.onclick=()=>{dialog.close();openRelated(row);};
        group.append(button);
      }
      if (!result.items.length) group.textContent='No linked records.';
    } catch(error) {group.textContent=error.message;}
  };
})();
