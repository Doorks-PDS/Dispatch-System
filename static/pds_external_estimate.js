window.PdsExternalEstimate = (() => {
  const el=(tag,text='')=>{const node=document.createElement(tag);node.textContent=text;return node;};
  const action=(text,run)=>{const b=el('button',text);b.type='button';b.className='btn';b.onclick=run;return b;};
  function review(record,openEditor){
    window.PDSOfficePanels('Invoice from imported estimate', (body,overlay)=>{
      const reference=el('strong','Estimate '+(record.number||'without a number'));
      const header=el('div');header.className='pds-external-actions';header.append(reference);
      if(record.has_file){
        const a=el('a','Open original ↗');a.target='_blank';a.rel='noopener';a.className='pds-original-link';
        a.href='/document-vault/pds/'+encodeURIComponent(record.id)+'/file?inline=1';header.append(a);
      }
      body.append(header,el('p',record.items.length?'Check each line against the original and keep the work you’re billing.':'Enter the lines you’re billing from the original estimate.'));
      if(record.tax_rate!=null) body.append(el('p','Sales tax on the estimate · '+record.tax_rate+'%. Review this rate for the invoice date.'));
      if(record.notes){const notes=el('details');notes.append(el('summary','Imported notes'),el('p',record.notes));body.append(notes);}
      const form=el('form'),lines=el('div');form.append(lines);
      function add(item={}){
        const row=el('fieldset');row.className='pds-import-invoice-line';
        const title=el('legend','Invoice line');row.append(title);
        function input(label,key,type,initial){
          const wrap=el('label',label);const n=el('input');n.className='input';n.type=type;n.name=key;
          if(type==='number'){n.min=key==='qty'?'0.0001':'0';n.step='any';} n.value=initial??'';n.required=true;wrap.append(n);row.append(wrap);
        }
        input('Description','description','text',item.description||item.code);
        input('Quantity','qty','number',item.qty);input('Unit price','rate','number',item.rate);
        const label=el('label','Tax');const tax=el('select');tax.name='tax';tax.setAttribute('aria-label','Tax treatment');tax.required=true;tax.className='input';
        tax.append(new Option('Select…',''),new Option('Taxable','yes'),new Option('Non-taxable','no'));
        tax.value=item.taxable==null?'':item.taxable?'yes':'no';label.append(tax);row.append(label);
        row.dataset.code=item.code||'';row.append(action('Remove line',()=>row.remove()));lines.append(row);
      }
      (record.items.length?record.items:[{}]).forEach(add);
      const submit=el('button','Continue to invoice');submit.type='submit';submit.className='btn btn-orange';
      const controls=el('div');controls.className='pds-external-actions';controls.append(action('Add line',()=>add()),submit);
      const check=el('input');check.type='checkbox';check.required=true;const confirm=el('label');confirm.append(check,document.createTextNode(' I checked the quantities, prices and tax treatment against the estimate.'));
      form.append(confirm,controls);body.append(form);
      form.onsubmit=event=>{
        event.preventDefault();
        if(!lines.children.length){add();form.reportValidity();return;}
        const items=[...lines.children].map(row=>({code:row.dataset.code,description:row.querySelector('[name=description]').value.trim(),
          qty:Number(row.querySelector('[name=qty]').value),rate:Number(row.querySelector('[name=rate]').value),
          taxable:row.querySelector('[name=tax]').value==='yes',kind:'other'}));
        if(items.some(i=>!i.description)){alert('Enter a description for each invoice line.');return;}
        overlay.remove();openEditor({...record,items});
      };
    });
  }
  return {review};
})();
